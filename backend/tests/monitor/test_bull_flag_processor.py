"""
Tests for bull_flag_processor.process_bull_flag_bot().

Tests bull flag strategy processing: open position exit checks (TSL/TTP),
new opportunity scanning, position entry, budget calculation, and category filtering.

Uses only methods that exist on ExchangeClient (create_market_order, not
create_market_buy_order / create_market_sell_order).
"""

from unittest.mock import AsyncMock, MagicMock, patch
import time

import pytest

from app.monitor.bull_flag_processor import _execute_bull_flag_entry_order, process_bull_flag_bot


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_bot(
    bot_id=1,
    name="BullFlagBot",
    is_active=True,
    account_id=10,
    user_id=1,
    strategy_config=None,
    budget_percentage=None,
):
    bot = MagicMock()
    bot.id = bot_id
    bot.name = name
    bot.is_active = is_active
    bot.account_id = account_id
    bot.user_id = user_id
    bot.strategy_type = "bull_flag"
    cfg = strategy_config or {
        "max_concurrent_positions": 5,
        "max_scan_coins": 100,
        "budget_mode": "percentage",
        "budget_percentage": 5.0,
    }
    bot.strategy_config = cfg
    if budget_percentage is not None:
        bot.budget_percentage = budget_percentage
    else:
        bot.budget_percentage = cfg.get("budget_percentage", 5.0)
    bot.reserved_usd_balance = 0.0
    bot.reserved_btc_balance = 0.0
    bot.get_quote_currency = MagicMock(return_value="USD")

    def _reserved(aggregate_value=None):
        if bot.budget_percentage and aggregate_value is not None:
            return float(aggregate_value) * (float(bot.budget_percentage) / 100.0)
        return 0.0

    bot.get_reserved_balance = _reserved
    return bot


def _make_position(pos_id=1, bot_id=1, product_id="BTC-USD", status="open", total_base_acquired=0.5):
    pos = MagicMock()
    pos.id = pos_id
    pos.bot_id = bot_id
    pos.product_id = product_id
    pos.status = status
    pos.total_base_acquired = total_base_acquired
    pos.total_quote_spent = 1000.0
    pos.user_id = 1
    pos.closing_via_limit = False
    pos.limit_close_order_id = None
    pos.closed_at = None
    pos.close_price = None
    return pos


def _make_monitor():
    monitor = MagicMock()
    monitor.exchange = MagicMock()
    # Entry-mechanics double stands in for a paper exchange (safeguard off).
    monitor.exchange.is_paper_trading = MagicMock(return_value=True)
    monitor.exchange.supports_stable_order_identity = False
    monitor.exchange.get_current_price = AsyncMock(return_value=50000.0)
    # Only real ExchangeClient market primitive
    monitor.exchange.create_market_order = AsyncMock(
        return_value={
            "success": True,
            "order_id": "ord-123",
            "filled_size": "0.666",
            "filled_value": "100.0",
            "average_filled_price": "150.0",
            "success_response": {"order_id": "ord-123"},
        }
    )
    # Must NOT exist / not be used
    if hasattr(monitor.exchange, "create_market_buy_order"):
        del monitor.exchange.create_market_buy_order
    monitor.exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
    return monitor


def _make_opportunity(product_id="SOL-USD", entry_price=150.0):
    return {
        "product_id": product_id,
        "pattern": {
            "entry_price": entry_price,
            "stop_loss": entry_price * 0.95,
            "take_profit_target": entry_price * 1.10,
        },
    }


def _mock_fill(base=0.666, quote=100.0, price=150.0, fees=0.1):
    fill = MagicMock()
    fill.filled_size = base
    fill.filled_value = quote
    fill.average_price = price
    fill.total_fees = fees
    fill.reconciled = True
    return fill


def _patch_reconcile(fill=None):
    return patch(
        "app.trading_engine.fill_reconciler.reconcile_order_fill",
        new_callable=AsyncMock,
        return_value=fill or _mock_fill(),
    )


def _patch_buy_trade():
    return patch(
        "app.trading_engine.buy_executor._create_buy_trade_record",
        new_callable=AsyncMock,
        return_value=MagicMock(id=1),
    )


def _patch_exit_success(trade=None):
    """Patch shared sell executor path for exits."""

    async def _fake_exit(monitor, db, bot, position, current_price, reason):
        position.status = "closed"
        return True, 10.0, 1.5

    return patch(
        "app.monitor.bull_flag_processor._execute_bull_flag_exit",
        new_callable=AsyncMock,
        side_effect=_fake_exit,
    )


# ===========================================================================
# Class: TestBullFlagExitSignals
# ===========================================================================


class TestBullFlagExitSignals:
    """Tests for checking trailing stop / take profit on existing positions."""

    @pytest.mark.asyncio
    async def test_open_positions_are_isolated_to_exact_account(self, db_session):
        """Corrupt cross-account rows must not consume capacity or trigger exits."""
        from app.models import Account, Bot, Position, User

        owner = User(email="bull-owner@example.com", hashed_password="x", is_active=True)
        other_user = User(email="bull-other@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, other_user])
        await db_session.flush()

        target_account = Account(user_id=owner.id, name="Target", type="cex", is_active=True)
        same_user_account = Account(user_id=owner.id, name="Other", type="cex", is_active=True)
        other_user_account = Account(user_id=other_user.id, name="Foreign", type="cex", is_active=True)
        db_session.add_all([target_account, same_user_account, other_user_account])
        await db_session.flush()

        bot = Bot(
            user_id=owner.id,
            account_id=target_account.id,
            name="Scoped bull flag",
            strategy_type="bull_flag",
            strategy_config={},
            is_active=False,
        )
        db_session.add(bot)
        await db_session.flush()

        target_position = Position(
            bot_id=bot.id,
            account_id=target_account.id,
            user_id=owner.id,
            product_id="BTC-USD",
            status="open",
        )
        db_session.add_all([
            target_position,
            Position(
                bot_id=bot.id,
                account_id=same_user_account.id,
                user_id=owner.id,
                product_id="ETH-USD",
                status="open",
            ),
            Position(
                bot_id=bot.id,
                account_id=other_user_account.id,
                user_id=other_user.id,
                product_id="SOL-USD",
                status="open",
            ),
        ])
        await db_session.flush()

        with patch(
            "app.monitor.bull_flag_processor._check_bull_flag_exits",
            new_callable=AsyncMock,
        ) as check_exits:
            await process_bull_flag_bot(_make_monitor(), db_session, bot)

        positions = check_exits.await_args.args[3]
        assert [position.id for position in positions] == [target_position.id]

    @pytest.mark.asyncio
    async def test_exit_triggered_sells_position(self, db_session):
        """When TSL/TTP triggers, exit goes through shared force-market sell path."""
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(True, "Trailing stop loss triggered"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), _patch_exit_success(), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["exits"]) == 1
        assert result["exits"][0]["reason"] == "Trailing stop loss triggered"
        assert pos.status == "closed"

    @pytest.mark.asyncio
    async def test_exit_not_triggered_holds(self, db_session):
        """When exit conditions not met, position is held."""
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(False, "Price within range"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor._execute_bull_flag_exit",
            new_callable=AsyncMock,
        ) as mock_exit, patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["exits"]) == 0
        mock_exit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_exit_price_fetch_fails_skips_position(self, db_session):
        """When price fetch fails, the position check is skipped gracefully."""
        monitor = _make_monitor()
        monitor.exchange.get_current_price = AsyncMock(return_value=0)

        bot = _make_bot()
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["exits"]) == 0
        assert len(result["errors"]) == 0

    @pytest.mark.asyncio
    async def test_exit_sell_order_failure_logged(self, db_session):
        """When sell execution fails, error is logged."""
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(True, "TSL hit"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor._execute_bull_flag_exit",
            new_callable=AsyncMock,
            side_effect=Exception("Exchange down"),
        ), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["errors"]) == 1
        assert "Sell error" in result["errors"][0]

    @pytest.mark.asyncio
    async def test_exit_no_fill_does_not_count_exit(self, db_session):
        """If force-market returns no fill, do not report exit success."""
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(True, "TSL hit"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor._execute_bull_flag_exit",
            new_callable=AsyncMock,
            return_value=(False, 0.0, 0.0),
        ), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["exits"]) == 0
        assert any("no fill" in e for e in result["errors"])


# ===========================================================================
# Class: TestBullFlagStoppedBot
# ===========================================================================


class TestBullFlagStoppedBot:
    """Stopped bots must manage exits only — no scan/entry."""

    @pytest.mark.asyncio
    async def test_stopped_bot_exits_only_no_scan(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot(is_active=False)
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(False, "Holding"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[_make_opportunity()],
        ) as mock_scan:
            result = await process_bull_flag_bot(monitor, db_session, bot)

        mock_scan.assert_not_awaited()
        assert result["scanned"] == 0
        assert len(result["entries"]) == 0
        monitor.exchange.create_market_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_stopped_bot_still_exits(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot(is_active=False)
        pos = _make_position()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(True, "Trailing take profit triggered"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), _patch_exit_success(), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
        ) as mock_scan:
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["exits"]) == 1
        mock_scan.assert_not_awaited()


# ===========================================================================
# Class: TestBullFlagScanning
# ===========================================================================


class TestBullFlagScanning:
    """Tests for scanning for new bull flag opportunities."""

    @pytest.mark.asyncio
    async def test_stream_owned_bot_does_not_scan_or_open_direct_entries(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot()

        with (
            patch("app.market_stream.ownership.rest_owns_new_entries", return_value=False),
            patch(
                "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
                new_callable=AsyncMock,
            ) as scan,
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert result["entries"] == []
        scan.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_at_max_positions_skips_scan(self, db_session):
        """When at max_concurrent_positions, scanning is skipped."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 1,
            "max_scan_coins": 100,
        })

        pos = _make_position()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(False, "Holding"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert result["scanned"] == 0

    @pytest.mark.asyncio
    async def test_scan_finds_opportunities(self, db_session):
        """Scanner finds opportunities and counts them."""
        monitor = _make_monitor()
        bot = _make_bot()

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar_one_or_none.return_value = None
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        opportunities = [
            _make_opportunity("SOL-USD"),
            _make_opportunity("AVAX-USD"),
            {"product_id": "LOW-USD", "pattern": None},
        ]

        db_session.flush = AsyncMock()
        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=opportunities,
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD", "AVAX-USD", "LOW-USD"],
        ), patch(
            "app.monitor.bull_flag_processor.setup_bull_flag_position_stops",
        ), _patch_reconcile(), _patch_buy_trade():
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert result["scanned"] == 3
        assert result["opportunities"] == 2


# ===========================================================================
# Class: TestBullFlagEntry
# ===========================================================================


class TestBullFlagEntry:
    """Tests for entering new bull flag positions."""

    @pytest.mark.asyncio
    async def test_enters_position_with_create_market_order_buy(self, db_session):
        """Valid opportunity uses create_market_order(side=BUY), not create_market_buy_order."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
        })

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.add = MagicMock()

        opp = _make_opportunity("SOL-USD", entry_price=150.0)

        db_session.flush = AsyncMock()
        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[opp],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ), patch(
            "app.monitor.bull_flag_processor.setup_bull_flag_position_stops",
        ) as mock_stops, _patch_reconcile(), _patch_buy_trade() as mock_trade:
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 1
        assert result["entries"][0]["product_id"] == "SOL-USD"
        monitor.exchange.create_market_order.assert_called()
        call_kwargs = monitor.exchange.create_market_order.await_args
        assert call_kwargs.kwargs.get("side") == "BUY" or (
            len(call_kwargs.args) >= 2 and call_kwargs.args[1] == "BUY"
        ) or call_kwargs.kwargs.get("side") == "BUY"
        mock_stops.assert_called_once()
        mock_trade.assert_awaited()
        db_session.add.assert_called()
        added_pos = db_session.add.call_args[0][0]
        assert added_pos.user_id == bot.user_id

    @pytest.mark.asyncio
    async def test_stable_exchange_bull_flag_entry_uses_shared_authorizer(self, db_session):
        from app.market_stream.entry_authorizer import FinalEntryAuthorizer
        from app.market_stream.execution_fence import ExecutionDecision

        monitor = _make_monitor()
        monitor.exchange.supports_stable_order_identity = True
        redis = AsyncMock()
        redis.eval = AsyncMock(side_effect=[1, 1, 1, 1])
        monitor._final_entry_authorizer = FinalEntryAuthorizer(redis)
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
            "timeframe": "FIFTEEN_MINUTE",
        })
        confirmation_start = int(time.time()) // 900 * 900 - 900
        opportunity = _make_opportunity("SOL-USD", entry_price=150.0)
        opportunity["pattern"]["confirmation_timestamp"] = confirmation_start
        decision = ExecutionDecision(
            bot.account_id,
            bot.id,
            bot.user_id,
            "SOL-USD",
            "FIFTEEN_MINUTE",
            confirmation_start,
            "base_order",
        )
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar_one_or_none.return_value = None
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.flush = AsyncMock()
        db_session.add = MagicMock()

        with (
            patch(
                "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
                new_callable=AsyncMock,
                return_value=[opportunity],
            ),
            patch(
                "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
                new_callable=AsyncMock,
                return_value=["SOL-USD"],
            ),
            patch("app.monitor.bull_flag_processor.setup_bull_flag_position_stops"),
            _patch_reconcile(),
            _patch_buy_trade(),
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 1
        assert monitor.exchange.create_market_order.await_args.kwargs[
            "client_order_id"
        ] == decision.stable_order_identity
        assert redis.eval.await_count == 4

    @pytest.mark.asyncio
    async def test_stable_bull_flag_replay_returns_existing_exact_account_trade_without_rebooking(
        self,
        db_session,
    ):
        monitor = _make_monitor()
        monitor.exchange.supports_stable_order_identity = True
        bot = _make_bot()
        session = MagicMock(stable_order_identity="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082")
        session.begin_submission = AsyncMock()
        session.finish_booked = AsyncMock()
        existing_trade = MagicMock(id=88, order_id="order-abc")

        with (
            patch(
                "app.trading_engine.buy_executor._find_existing_stable_buy_trade",
                new_callable=AsyncMock,
                return_value=existing_trade,
            ) as find_existing,
            patch(
                "app.trading_engine.fill_reconciler.reconcile_order_fill",
                new_callable=AsyncMock,
            ) as reconcile,
        ):
            entry = await _execute_bull_flag_entry_order(
                monitor,
                db_session,
                bot,
                "SOL-USD",
                _make_opportunity("SOL-USD")["pattern"],
                100.0,
                session,
            )

        assert entry is None
        find_existing.assert_awaited_once_with(db_session, bot, "ord-123")
        reconcile.assert_not_awaited()
        session.finish_booked.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_skips_existing_product(self, db_session):
        """Does not enter a position for a product that already has an open position."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
        })

        existing_pos = _make_position(product_id="SOL-USD")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_pos]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        opp = _make_opportunity("SOL-USD")

        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(False, "Holding"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[opp],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 0
        # create_market_order may not be called for buy; exit path also unused
        buy_calls = [
            c for c in monitor.exchange.create_market_order.await_args_list
            if (c.kwargs.get("side") == "BUY" or (c.args and "BUY" in c.args))
        ]
        assert buy_calls == []

    @pytest.mark.asyncio
    async def test_position_size_below_minimum_skipped(self, db_session):
        """When calculated position size < $10, entry is skipped."""
        monitor = _make_monitor()
        monitor.exchange.calculate_market_budget = AsyncMock(return_value=100.0)

        bot = _make_bot(
            strategy_config={
                "max_concurrent_positions": 5,
                "max_scan_coins": 100,
                "budget_mode": "percentage",
                "budget_percentage": 0.001,
            },
            budget_percentage=0.001,
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        opp = _make_opportunity("SOL-USD", entry_price=150.0)

        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[opp],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 0
        monitor.exchange.create_market_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_entry_respects_available_slots(self, db_session):
        """Only enters up to available_slots (max_concurrent - open_count) positions."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 2,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
        })

        existing = _make_position(product_id="BTC-USD")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing]
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.add = MagicMock()

        opps = [
            _make_opportunity("SOL-USD"),
            _make_opportunity("AVAX-USD"),
            _make_opportunity("LINK-USD"),
        ]

        db_session.flush = AsyncMock()
        with patch(
            "app.monitor.bull_flag_processor.check_bull_flag_exit_conditions",
            new_callable=AsyncMock,
            return_value=(False, "Holding"),
        ), patch(
            "app.monitor.bull_flag_processor.log_scanner_decision",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=opps,
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD", "AVAX-USD", "LINK-USD"],
        ), patch(
            "app.monitor.bull_flag_processor.setup_bull_flag_position_stops",
        ), _patch_reconcile(), _patch_buy_trade():
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 1

    @pytest.mark.asyncio
    async def test_entry_error_logged(self, db_session):
        """When buy order fails, error is captured in results."""
        monitor = _make_monitor()
        monitor.exchange.create_market_order = AsyncMock(
            side_effect=Exception("Insufficient funds"),
        )

        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
        })

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()

        opp = _make_opportunity("SOL-USD")

        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[opp],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ):
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["errors"]) == 1
        assert "Entry error" in result["errors"][0]

    @pytest.mark.asyncio
    async def test_entry_fails_closed_when_fill_unconfirmed(self, db_session):
        """Zero fill from reconciler must not create a position."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
        })
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.add = MagicMock()

        zero = _mock_fill(base=0.0, quote=0.0, price=0.0)
        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[_make_opportunity("SOL-USD")],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ), _patch_reconcile(zero), _patch_buy_trade() as mock_trade:
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 0
        assert any("fill unconfirmed" in e for e in result["errors"])
        mock_trade.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_uses_bot_budget_percentage_not_only_strategy_config(self, db_session):
        """Bot-level budget_percentage via get_reserved_balance drives size."""
        monitor = _make_monitor()
        monitor.exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
        bot = _make_bot(
            strategy_config={
                "max_concurrent_positions": 5,
                "max_scan_coins": 100,
                "budget_mode": "percentage",
                "budget_percentage": 99.0,  # would be huge if strategy config won
            },
            budget_percentage=5.0,  # authoritative
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.add = MagicMock()
        db_session.flush = AsyncMock()

        opp = _make_opportunity("SOL-USD", entry_price=100.0)

        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=[opp],
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ), patch(
            "app.monitor.bull_flag_processor.setup_bull_flag_position_stops",
        ), _patch_reconcile(), _patch_buy_trade():
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 1
        # funds should be ~5% of 10000 = 500
        call = monitor.exchange.create_market_order.await_args
        funds = call.kwargs.get("funds") or (call.args[3] if len(call.args) > 3 else None)
        if funds is None:
            funds = call.kwargs.get("funds")
        assert funds is not None
        assert abs(float(funds) - 500.0) < 0.01


# ===========================================================================
# Class: TestBullFlagCategoryFilter
# ===========================================================================


class TestBullFlagCategoryFilter:
    """Tests for category filtering of opportunities."""

    @pytest.mark.asyncio
    async def test_category_filter_applied(self, db_session):
        """When allowed_categories is set, opportunities are filtered."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_positions": 5,
            "max_scan_coins": 100,
            "budget_mode": "fixed_usd",
            "fixed_usd_amount": 100.0,
            "allowed_categories": ["APPROVED"],
        })

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.commit = AsyncMock()
        db_session.add = MagicMock()
        db_session.flush = AsyncMock()

        opps = [
            _make_opportunity("SOL-USD"),
            _make_opportunity("MEME-USD"),
        ]

        with patch(
            "app.monitor.bull_flag_processor.scan_for_bull_flag_opportunities",
            new_callable=AsyncMock,
            return_value=opps,
        ), patch(
            "app.services.coin_category_filter.filter_pairs_by_allowed_categories",
            new_callable=AsyncMock,
            return_value=["SOL-USD"],
        ), patch(
            "app.monitor.bull_flag_processor.setup_bull_flag_position_stops",
        ), _patch_reconcile(), _patch_buy_trade():
            result = await process_bull_flag_bot(monitor, db_session, bot)

        assert len(result["entries"]) == 1
        assert result["entries"][0]["product_id"] == "SOL-USD"


# ===========================================================================
# Class: TestBullFlagTopLevelError
# ===========================================================================


class TestBullFlagTopLevelError:
    """Tests for top-level exception handling."""

    @pytest.mark.asyncio
    async def test_top_level_exception_returns_error(self, db_session):
        """A top-level exception is caught and returned as error dict."""
        monitor = _make_monitor()
        bot = _make_bot()

        db_session.execute = AsyncMock(side_effect=RuntimeError("DB crashed"))

        result = await process_bull_flag_bot(monitor, db_session, bot)
        assert "error" in result
        assert "DB crashed" in result["error"]
