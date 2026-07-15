"""
Tests for backend/app/trading_engine/buy_executor.py

Covers:
- execute_buy: market buy order execution (happy path, validation failure, exchange error, shutdown)
- execute_limit_buy: limit buy order placement (happy path, propguard block, no order_id)
- execute_buy_close_short: closing short positions via market buy (happy path, zero BTC, shutdown)
"""

import pytest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from app.trading_engine.buy_executor import (
    _find_existing_stable_buy_trade,
    _find_existing_stable_pending_order,
    execute_buy,
    execute_limit_buy,
)
from app.trading_engine.buy_executor_close_short import (
    execute_buy_close_short,
    _reconcile_close_short_fill,
)
from app.models import Account, Bot, PendingOrder, Position, Trade, User
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# Helpers — build minimal ORM-like objects for testing
# ---------------------------------------------------------------------------


def _make_bot(**overrides):
    bot = MagicMock()
    bot.id = overrides.get("id", 1)
    bot.user_id = overrides.get("user_id", 10)
    bot.account_id = overrides.get("account_id", 101)
    bot.strategy_config = overrides.get("strategy_config", {})
    return bot


def _make_position(**overrides):
    pos = MagicMock()
    pos.id = overrides.get("id", 100)
    pos.bot_id = overrides.get("bot_id", 1)
    pos.user_id = overrides.get("user_id", 10)
    pos.account_id = overrides.get("account_id", 101)
    pos.product_id = overrides.get("product_id", "ETH-USD")
    pos.strategy_config_snapshot = overrides.get("strategy_config_snapshot", {})
    pos.total_quote_spent = overrides.get("total_quote_spent", 0.0)
    pos.total_base_acquired = overrides.get("total_base_acquired", 0.0)
    pos.average_buy_price = overrides.get("average_buy_price", 0.0)
    pos.last_error_message = overrides.get("last_error_message", None)
    pos.last_error_timestamp = overrides.get("last_error_timestamp", None)
    # Default to non-None so get_next_user_deal_number is NOT called in most tests
    pos.user_deal_number = overrides.get("user_deal_number", 1)
    pos.user_attempt_number = overrides.get("user_attempt_number", 1)
    pos.direction = overrides.get("direction", "long")
    pos.status = overrides.get("status", "open")
    pos.short_total_sold_base = overrides.get("short_total_sold_base", None)
    pos.short_total_sold_quote = overrides.get("short_total_sold_quote", None)
    pos.short_average_sell_price = overrides.get("short_average_sell_price", None)
    pos.closing_via_limit = overrides.get("closing_via_limit", False)
    pos.limit_close_order_id = overrides.get("limit_close_order_id", None)
    pos.closed_at = overrides.get("closed_at", None)
    pos.profit_quote = overrides.get("profit_quote", None)
    pos.profit_percentage = overrides.get("profit_percentage", None)
    pos.profit_usd = overrides.get("profit_usd", None)
    pos.entry_fees_quote = overrides.get("entry_fees_quote", 0.0)
    pos.exit_fees_quote = overrides.get("exit_fees_quote", 0.0)
    return pos


def _make_exchange(**overrides):
    exchange = AsyncMock()
    exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
    exchange.get_order = AsyncMock(return_value={
        "filled_size": "1.0",
        "filled_value": "3000.0",
        "average_filled_price": "3000.0",
        "total_fees": "4.5",
    })
    exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
    exchange.get_ticker = AsyncMock(return_value={
        "best_bid": "2999.0",
        "best_ask": "3001.0",
    })
    for k, v in overrides.items():
        setattr(exchange, k, v)
    return exchange


def _make_trading_client(**overrides):
    tc = AsyncMock()
    tc.buy = AsyncMock(return_value={
        "success_response": {"order_id": "order-abc-123"},
        "error_response": {},
    })
    tc.buy_limit = AsyncMock(return_value={
        "success_response": {"order_id": "limit-order-456"},
    })
    tc.sell = AsyncMock()
    tc.invalidate_balance_cache = AsyncMock()
    tc.get_order = AsyncMock(return_value={
        "filled_size": 1.0,
        "average_filled_price": 3000.0,
    })
    for k, v in overrides.items():
        setattr(tc, k, v)
    return tc


def _make_db():
    db = AsyncMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=result)
    return db


# ---------------------------------------------------------------------------
# Common patches applied to every test in this module
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _patch_externals():
    """Patch out shutdown_manager, ws_manager, order_logger, validate_order_size, etc."""
    sm = MagicMock()
    sm.is_shutting_down = False
    sm.increment_in_flight = AsyncMock()
    sm.decrement_in_flight = AsyncMock()

    with (
        patch("app.trading_engine.buy_executor.shutdown_manager", sm),
        patch("app.trading_engine.buy_executor.broadcast_backend", AsyncMock()),
        patch("app.trading_engine.buy_executor.log_order_to_history", new_callable=AsyncMock),
        patch("app.trading_engine.buy_executor.validate_order_size", new_callable=AsyncMock, return_value=(True, None)),
        # Close-short path was extracted to buy_executor_close_short; patch the
        # same externals in its namespace too.
        patch("app.trading_engine.buy_executor_close_short.shutdown_manager", sm),
        patch("app.trading_engine.buy_executor_close_short.broadcast_backend", AsyncMock()),
        patch("app.trading_engine.buy_executor_close_short.log_order_to_history", new_callable=AsyncMock),
        patch("app.trading_engine.fill_reconciler.get_base_precision", return_value=8),
    ):
        yield sm


# ===========================================================================
# execute_buy
# ===========================================================================


@pytest.mark.asyncio
async def test_stable_order_ledger_queries_are_exact_account_and_bot_scoped(db_session):
    owner = User(email="stable-order-owner@example.com", hashed_password="x", created_at=utcnow())
    outsider = User(email="stable-order-outsider@example.com", hashed_password="x", created_at=utcnow())
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(user_id=owner.id, name="Target", type="cex", exchange="coinbase"),
        Account(user_id=owner.id, name="Same user", type="cex", exchange="coinbase"),
        Account(user_id=outsider.id, name="Different user", type="cex", exchange="coinbase"),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    bots = [
        Bot(
            user_id=account.user_id, account_id=account.id, name=f"Stable bot {index}",
            strategy_type="indicator_based", strategy_config={}, product_ids=["BTC-USD"],
        )
        for index, account in enumerate(accounts)
    ]
    db_session.add_all(bots)
    await db_session.flush()
    positions = [
        Position(
            bot_id=bot.id, account_id=account.id, user_id=account.user_id,
            product_id="BTC-USD", status="open",
        )
        for bot, account in zip(bots, accounts)
    ]
    db_session.add_all(positions)
    await db_session.flush()
    foreign_trades = [
        Trade(
            position_id=position.id, side="buy", quote_amount=10.0, base_amount=0.001,
            price=10000.0, trade_type="initial", order_id="shared-order",
        )
        for position in positions[1:]
    ]
    foreign_pending = [
        PendingOrder(
            position_id=position.id, bot_id=bot.id, order_id=order_id,
            product_id="BTC-USD", side="BUY", order_type="LIMIT", limit_price=10000.0,
            quote_amount=10.0, base_amount=0.001, trade_type="initial", status="pending",
        )
        for position, bot, order_id in zip(
            positions[1:], bots[1:], ("same-user-pending", "different-user-pending"),
        )
    ]
    db_session.add_all([*foreign_trades, *foreign_pending])
    await db_session.flush()

    assert await _find_existing_stable_buy_trade(db_session, bots[0], "shared-order") is None
    assert await _find_existing_stable_pending_order(db_session, bots[0], "same-user-pending") is None
    assert await _find_existing_stable_pending_order(db_session, bots[0], "different-user-pending") is None

    target_trade = Trade(
        position_id=positions[0].id, side="buy", quote_amount=10.0, base_amount=0.001,
        price=10000.0, trade_type="initial", order_id="target-order",
    )
    target_pending = PendingOrder(
        position_id=positions[0].id, bot_id=bots[0].id, order_id="target-pending",
        product_id="BTC-USD", side="BUY", order_type="LIMIT", limit_price=10000.0,
        quote_amount=10.0, base_amount=0.001, trade_type="initial", status="pending",
    )
    db_session.add_all([target_trade, target_pending])
    await db_session.flush()

    assert await _find_existing_stable_buy_trade(db_session, bots[0], "target-order") is target_trade
    assert await _find_existing_stable_pending_order(db_session, bots[0], "target-pending") is target_pending


class TestExecuteBuy:
    """Tests for execute_buy() — market buy order execution."""

    @pytest.mark.asyncio
    async def test_happy_path_market_buy_creates_trade(self):
        """Happy path: market buy succeeds and returns a Trade-like object."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
        )

        assert trade is not None
        assert trade.side == "buy"
        assert trade.trade_type == "initial"
        assert trade.order_id == "order-abc-123"
        # Position totals should be updated
        assert position.total_quote_spent == 3000.0
        assert position.total_base_acquired == 1.0
        assert trade.fee_quote == pytest.approx(4.5)
        assert position.entry_fees_quote == pytest.approx(4.5)
        # DB should be committed
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    async def test_market_buy_forwards_stable_client_order_id(self):
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(),
            product_id="ETH-USD",
            position=_make_position(),
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            client_order_id=stable_id,
        )

        assert trade is not None
        assert tc.buy.await_args.kwargs["client_order_id"] == stable_id

    @pytest.mark.asyncio
    async def test_market_buy_revalidates_authorization_at_actual_submit_boundary(self):
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"
        entry_authorization = MagicMock(stable_order_identity=stable_id)
        entry_authorization.begin_submission = AsyncMock()
        entry_authorization.finish_booked = AsyncMock()

        async def _buy(**kwargs):
            entry_authorization.begin_submission.assert_awaited_once_with()
            return {
                "success_response": {"order_id": "order-abc-123"},
                "error_response": {},
            }

        tc.buy.side_effect = _buy
        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(),
            product_id="ETH-USD",
            position=_make_position(),
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            entry_authorization=entry_authorization,
        )

        assert trade is not None
        assert tc.buy.await_args.kwargs["client_order_id"] == stable_id
        entry_authorization.finish_booked.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_stable_market_replay_returns_exact_account_trade_without_rebooking(self):
        db = _make_db()
        existing_trade = MagicMock()
        existing_trade.order_id = "order-abc-123"
        existing_trade.position_id = 90
        db.execute.return_value.scalar_one_or_none.return_value = existing_trade
        position = _make_position(total_quote_spent=3000.0, total_base_acquired=1.0)
        tc = _make_trading_client()

        trade = await execute_buy(
            db=db,
            exchange=_make_exchange(),
            trading_client=tc,
            bot=_make_bot(account_id=101),
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            client_order_id="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
        )

        assert trade is existing_trade
        assert position.total_quote_spent == pytest.approx(3000.0)
        assert position.total_base_acquired == pytest.approx(1.0)
        db.add.assert_not_called()
        tc.invalidate_balance_cache.assert_not_awaited()
        statement = db.execute.await_args.args[0]
        assert "positions.account_id" in str(statement)
        assert 101 in statement.compile().params.values()

    @pytest.mark.asyncio
    async def test_stable_paper_replay_checks_durable_ledger_before_balance_mutation(self):
        db = _make_db()
        existing_trade = MagicMock()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"
        existing_trade.order_id = f"paper-{stable_id}"
        db.execute.return_value.scalar_one_or_none.return_value = existing_trade
        exchange = _make_exchange()
        exchange.is_paper_trading = MagicMock(return_value=True)
        tc = _make_trading_client()

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(account_id=101),
            product_id="ETH-USD",
            position=_make_position(account_id=101),
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            client_order_id=stable_id,
        )

        assert trade is existing_trade
        tc.buy.assert_not_awaited()
        db.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_stable_market_order_rejects_position_from_another_account(self):
        tc = _make_trading_client()

        with pytest.raises(ValueError, match="exact account and bot"):
            await execute_buy(
                db=_make_db(),
                exchange=_make_exchange(),
                trading_client=tc,
                bot=_make_bot(account_id=101),
                product_id="ETH-USD",
                position=_make_position(account_id=202),
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
                client_order_id="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
            )

        tc.buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stable_market_order_rejects_position_from_another_bot(self):
        tc = _make_trading_client()

        with pytest.raises(ValueError, match="exact account and bot"):
            await execute_buy(
                db=_make_db(),
                exchange=_make_exchange(),
                trading_client=tc,
                bot=_make_bot(id=1, account_id=101),
                product_id="ETH-USD",
                position=_make_position(bot_id=2, account_id=101),
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
                client_order_id="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
            )

        tc.buy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_post_only_entry_with_no_bid_raises_not_returns_none(self):
        """Regression: a post_only_limit base order with no bid must RAISE, not
        return None. The caller treats None as 'limit order placed' and would
        otherwise leave a brand-new position open+empty forever."""
        db = _make_db()
        exchange = _make_exchange()
        exchange.get_ticker = AsyncMock(return_value={"best_ask": "3001", "best_bid": "0"})
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(strategy_config_snapshot={"base_execution_type": "post_only_limit"})

        with pytest.raises(ValueError, match="no bid"):
            await execute_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
            )
        # And it must NOT have placed any order.
        tc.buy_limit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_buy_records_trigger_reason_from_signal_data(self):
        """The executed trade captures the trigger_reason carried in signal_data."""
        db = _make_db()
        trade = await execute_buy(
            db=db,
            exchange=_make_exchange(),
            trading_client=_make_trading_client(),
            bot=_make_bot(),
            product_id="ETH-USD",
            position=_make_position(),
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            signal_data={"trigger_reason": "RSI(14) < 30 on 15m"},
        )
        assert trade is not None
        assert trade.trigger_reason == "RSI(14) < 30 on 15m"

    @pytest.mark.asyncio
    async def test_buy_updates_average_price(self):
        """When adding to an existing position, average buy price is recalculated."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        # Existing position that already has some holdings
        position = _make_position(total_quote_spent=1000.0, total_base_acquired=0.5)

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="dca",
        )

        assert trade is not None
        # Position should now have 1000 + 3000 = 4000 spent, 0.5 + 1.0 = 1.5 acquired
        assert position.total_quote_spent == pytest.approx(4000.0)
        assert position.total_base_acquired == pytest.approx(1.5)
        assert position.average_buy_price == pytest.approx(4000.0 / 1.5)

    @pytest.mark.asyncio
    async def test_buy_during_shutdown_raises_runtime_error(self, _patch_externals):
        """Failure: orders rejected when shutdown is in progress."""
        _patch_externals.is_shutting_down = True

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        with pytest.raises(RuntimeError, match="shutdown in progress"):
            await execute_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
            )

    @pytest.mark.asyncio
    async def test_buy_validation_failure_raises_value_error(self):
        """Failure: order validation fails (below minimum size)."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        with patch(
            "app.trading_engine.buy_executor.validate_order_size",
            new_callable=AsyncMock,
            return_value=(False, "Order too small"),
        ):
            with pytest.raises(ValueError, match="Order too small"):
                await execute_buy(
                    db=db,
                    exchange=exchange,
                    trading_client=tc,
                    bot=bot,
                    product_id="ETH-USD",
                    position=position,
                    quote_amount=0.001,
                    current_price=3000.0,
                    trade_type="initial",
                    commit_on_error=True,
                )

    @pytest.mark.asyncio
    async def test_buy_exchange_returns_no_order_id_raises(self):
        """Failure: exchange returns empty order_id (order rejected)."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy = AsyncMock(return_value={
            "success_response": {"order_id": ""},
            "error_response": {"message": "Insufficient funds", "error": "INSUFFICIENT_FUND"},
        })
        bot = _make_bot()
        position = _make_position()

        with pytest.raises(ValueError, match="Exchange order failed"):
            await execute_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
            )

    @pytest.mark.asyncio
    async def test_buy_propguard_block_raises_value_error(self):
        """Failure: PropGuard blocks the buy order."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy = AsyncMock(return_value={
            "blocked_by": "propguard",
            "error": "Daily loss limit exceeded",
        })
        bot = _make_bot()
        position = _make_position()

        with pytest.raises(ValueError, match="PropGuard blocked"):
            await execute_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
            )

    @pytest.mark.asyncio
    async def test_safety_order_limit_route(self):
        """Edge case: safety order with limit config routes to execute_limit_buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            strategy_config_snapshot={"dca_execution_type": "limit"}
        )

        # execute_limit_buy returns a PendingOrder, execute_buy should return None for limit orders
        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=50.0,
            current_price=2900.0,
            trade_type="safety_order_1",
        )

        assert trade is None
        tc.buy_limit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_buy_clears_previous_errors_on_success(self):
        """After a successful buy, position error fields are cleared."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            last_error_message="Previous DCA failed",
            last_error_timestamp=datetime(2025, 1, 1),
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="dca",
        )

        assert trade is not None
        assert position.last_error_message is None
        assert position.last_error_timestamp is None

    @pytest.mark.asyncio
    async def test_buy_btc_pair_fee_adjustment(self):
        """Edge case: BTC-denominated pair applies fee deduction to base amount."""
        db = _make_db()
        exchange = _make_exchange()
        # For BTC pair, fees are deducted from base amount
        exchange.get_order = AsyncMock(return_value={
            "filled_size": "10.0",
            "filled_value": "0.001",
            "average_filled_price": "0.0001",
            "total_fees": "0.0000015",  # fee in quote (BTC)
        })
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-BTC",
            position=position,
            quote_amount=0.001,
            current_price=0.0001,
            trade_type="initial",
        )

        assert trade is not None
        # base_amount should be less than gross due to fee adjustment
        assert trade.base_amount < 10.0

    @pytest.mark.asyncio
    async def test_buy_assigns_deal_number_on_first_trade(self):
        """First successful trade assigns a user_deal_number."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(user_deal_number=None)

        # The lazy import inside execute_buy does:
        #   from app.trading_engine.position_manager import get_next_user_deal_number
        # We mock the function at its source module
        with patch(
            "app.trading_engine.position_manager.get_next_user_deal_number",
            new_callable=AsyncMock,
            return_value=42,
        ):
            trade = await execute_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                current_price=3000.0,
                trade_type="initial",
            )

        assert trade is not None
        assert position.user_deal_number == 42

    @pytest.mark.asyncio
    async def test_base_execution_type_limit_routes_to_limit_buy(self):
        """Base order with base_execution_type='limit' routes to execute_limit_buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            strategy_config_snapshot={"base_execution_type": "limit"}
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
        )

        # Limit order path returns None trade
        assert trade is None
        tc.buy_limit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_post_only_entry_preserves_mode_and_stable_client_order_id(self):
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"
        position = _make_position(
            strategy_config_snapshot={"base_execution_type": "post_only_limit"}
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(),
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            client_order_id=stable_id,
        )

        assert trade is None
        assert tc.buy_limit.await_args.kwargs["post_only"] is True
        assert tc.buy_limit.await_args.kwargs["client_order_id"] == stable_id

    @pytest.mark.asyncio
    async def test_base_execution_type_market_routes_to_market_buy(self):
        """Base order with base_execution_type='market' (default) uses market buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            strategy_config_snapshot={"base_execution_type": "market"}
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
        )

        assert trade is not None
        tc.buy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dca_execution_type_limit_routes_to_limit_buy(self):
        """DCA order with dca_execution_type='limit' routes to execute_limit_buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            strategy_config_snapshot={"dca_execution_type": "limit"}
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=50.0,
            current_price=2900.0,
            trade_type="safety_order_1",
        )

        assert trade is None
        tc.buy_limit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dca_execution_type_market_uses_market_buy(self):
        """DCA order with dca_execution_type='market' (default) uses market buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            strategy_config_snapshot={"dca_execution_type": "market"}
        )

        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=50.0,
            current_price=2900.0,
            trade_type="safety_order_1",
        )

        assert trade is not None
        tc.buy.assert_awaited_once()


class TestExecuteBuyUnconfirmed:
    """A buy must not be booked from an unconfirmed (zero) fill — no $0 trade,
    no empty/advanced position. Mirror of the sell/short unconfirmed-fill guard."""

    @pytest.mark.asyncio
    async def test_zero_fill_buy_raises_and_does_not_book(self):
        """Order placed but exchange reports zero fill → raise, no trade, position untouched."""
        db = _make_db()
        exchange = _make_exchange()
        exchange.get_order = AsyncMock(return_value={
            "filled_size": "0", "filled_value": "0",
            "average_filled_price": "0", "total_fees": "0",
        })
        exchange.cancel_order = AsyncMock(return_value={"success": True})
        bot = _make_bot()
        position = _make_position(total_quote_spent=0.0, total_base_acquired=0.0)

        with patch("app.trading_engine.fill_reconciler.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(ValueError, match="did not confirm"):
                await execute_buy(
                    db=db, exchange=exchange, trading_client=_make_trading_client(),
                    bot=bot, product_id="ETH-USD", position=position,
                    quote_amount=100.0, current_price=3000.0, trade_type="initial",
                )

        # No $0 trade booked; position totals never advanced.
        db.add.assert_not_called()
        assert position.total_base_acquired == 0.0
        assert position.total_quote_spent == 0.0
        assert position.last_error_message is not None
        exchange.cancel_order.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_zero_fill_dca_does_not_advance_existing_position(self):
        """A DCA add that doesn't fill must not change an existing position's totals."""
        db = _make_db()
        exchange = _make_exchange()
        exchange.get_order = AsyncMock(return_value={
            "filled_size": "0", "filled_value": "0",
            "average_filled_price": "0", "total_fees": "0",
        })
        exchange.cancel_order = AsyncMock(return_value={"success": True})
        position = _make_position(total_quote_spent=1000.0, total_base_acquired=0.5)

        with patch("app.trading_engine.fill_reconciler.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(ValueError, match="did not confirm"):
                await execute_buy(
                    db=db, exchange=exchange, trading_client=_make_trading_client(),
                    bot=_make_bot(), product_id="ETH-USD", position=position,
                    quote_amount=50.0, current_price=2900.0, trade_type="safety_order_1",
                )

        # Existing totals unchanged (no phantom DCA add).
        assert position.total_quote_spent == 1000.0
        assert position.total_base_acquired == 0.5


# ===========================================================================
# execute_limit_buy
# ===========================================================================


class TestExecuteLimitBuy:
    """Tests for execute_limit_buy() — limit buy order placement."""

    @pytest.mark.asyncio
    async def test_happy_path_places_limit_order(self):
        """Happy path: limit order placed and PendingOrder record created."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        pending = await execute_limit_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            limit_price=2900.0,
            trade_type="safety_order_1",
        )

        assert pending is not None
        assert pending.order_id == "limit-order-456"
        assert pending.side == "BUY"
        assert pending.order_type == "LIMIT"
        assert pending.limit_price == 2900.0
        assert pending.status == "pending"
        db.add.assert_called()
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    async def test_limit_buy_forwards_stable_client_order_id(self):
        tc = _make_trading_client()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"

        pending = await execute_limit_buy(
            db=_make_db(),
            exchange=_make_exchange(),
            trading_client=tc,
            bot=_make_bot(),
            product_id="ETH-USD",
            position=_make_position(),
            quote_amount=100.0,
            limit_price=2900.0,
            trade_type="initial",
            client_order_id=stable_id,
        )

        assert pending is not None
        assert tc.buy_limit.await_args.kwargs["client_order_id"] == stable_id

    @pytest.mark.asyncio
    async def test_stable_limit_replay_returns_exact_account_pending_order_without_duplicate(self):
        db = _make_db()
        existing_pending = MagicMock()
        existing_pending.order_id = "limit-order-456"
        db.execute.return_value.scalar_one_or_none.return_value = existing_pending

        pending = await execute_limit_buy(
            db=db,
            exchange=_make_exchange(),
            trading_client=_make_trading_client(),
            bot=_make_bot(account_id=101),
            product_id="ETH-USD",
            position=_make_position(account_id=101),
            quote_amount=100.0,
            limit_price=2900.0,
            trade_type="initial",
            client_order_id="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
        )

        assert pending is existing_pending
        db.add.assert_not_called()
        statement = db.execute.await_args.args[0]
        assert "bots.account_id" in str(statement)
        assert 101 in statement.compile().params.values()

    @pytest.mark.asyncio
    async def test_stable_paper_limit_replay_checks_ledger_before_balance_mutation(self):
        db = _make_db()
        stable_id = "01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082"
        existing_pending = MagicMock()
        existing_pending.order_id = f"paper-{stable_id}"
        db.execute.return_value.scalar_one_or_none.return_value = existing_pending
        exchange = _make_exchange()
        exchange.is_paper_trading = MagicMock(return_value=True)
        tc = _make_trading_client()

        pending = await execute_limit_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(account_id=101),
            product_id="ETH-USD",
            position=_make_position(account_id=101),
            quote_amount=100.0,
            limit_price=2900.0,
            trade_type="initial",
            client_order_id=stable_id,
        )

        assert pending is existing_pending
        tc.buy_limit.assert_not_awaited()
        db.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_limit_buy_propguard_block_raises(self):
        """Failure: PropGuard blocks the limit buy order."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy_limit = AsyncMock(return_value={
            "blocked_by": "propguard",
            "error": "Safety check failed",
        })
        bot = _make_bot()
        position = _make_position()

        with pytest.raises(ValueError, match="PropGuard blocked"):
            await execute_limit_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                limit_price=2900.0,
                trade_type="safety_order_1",
            )

    @pytest.mark.asyncio
    async def test_limit_buy_no_order_id_raises(self):
        """Failure: exchange returns no order_id for limit order."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy_limit = AsyncMock(return_value={
            "success_response": {"order_id": ""},
        })
        bot = _make_bot()
        position = _make_position()

        with pytest.raises(ValueError, match="No order_id"):
            await execute_limit_buy(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="ETH-USD",
                position=position,
                quote_amount=100.0,
                limit_price=2900.0,
                trade_type="safety_order_2",
            )

    @pytest.mark.asyncio
    async def test_limit_buy_calculates_base_amount(self):
        """Edge case: base_amount is correctly computed from quote/price."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()

        pending = await execute_limit_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=2900.0,
            limit_price=2900.0,
            trade_type="safety_order_1",
        )

        assert pending.base_amount == pytest.approx(1.0)


# ===========================================================================
# execute_buy_close_short
# ===========================================================================


class TestExecuteBuyCloseShort:
    """Tests for execute_buy_close_short() — closing short positions."""

    @pytest.mark.asyncio
    async def test_happy_path_close_short_profitable(self):
        """Happy path: profitable short close (bought back cheaper than sold)."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        # Order details fetched by trading_client
        tc.get_order = AsyncMock(return_value={
            "filled_size": 0.5,
            "filled_value": 1400.0,
            "average_filled_price": 2800.0,
            "total_fees": 7.0,
        })
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,  # sold 0.5 BTC at $3000 avg
            short_average_sell_price=3000.0,
            entry_fees_quote=5.0,
        )

        trade, profit_quote, profit_pct = await execute_buy_close_short(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="BTC-USD",
            position=position,
            current_price=2800.0,
        )

        assert trade is not None
        assert trade.side == "buy"
        assert trade.trade_type == "close_short"
        # Net profit: (1500 - 5 entry fee) - (1400 + 7 exit fee) = 88
        assert trade.fee_quote == pytest.approx(7.0)
        assert position.exit_fees_quote == pytest.approx(7.0)
        assert profit_quote == pytest.approx(88.0)
        assert profit_pct == pytest.approx(88.0 / 1495.0 * 100)
        assert position.status == "closed"
        assert position.closed_at is not None

    @pytest.mark.asyncio
    async def test_close_short_no_btc_to_buy_back_raises(self):
        """Failure: position has no BTC to buy back."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.0,
        )

        with pytest.raises(ValueError, match="no BTC to buy back"):
            await execute_buy_close_short(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="BTC-USD",
                position=position,
                current_price=2800.0,
            )

    @pytest.mark.asyncio
    async def test_close_short_during_shutdown_raises(self, _patch_externals):
        """Failure: reject close-short during shutdown."""
        _patch_externals.is_shutting_down = True

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
        )

        with pytest.raises(RuntimeError, match="shutdown in progress"):
            await execute_buy_close_short(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="BTC-USD",
                position=position,
                current_price=2800.0,
            )

    @pytest.mark.asyncio
    async def test_close_short_propguard_block_raises(self):
        """Failure: PropGuard blocks the close-short buy order."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy = AsyncMock(return_value={
            "blocked_by": "propguard",
            "error": "Position size limit exceeded",
        })
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
        )

        with pytest.raises(ValueError, match="PropGuard blocked"):
            await execute_buy_close_short(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="BTC-USD",
                position=position,
                current_price=2800.0,
            )

    @pytest.mark.asyncio
    async def test_close_short_losing_trade(self):
        """Edge case: unprofitable short close (price went up)."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.get_order = AsyncMock(return_value={
            "filled_size": 0.5,
            "average_filled_price": 3200.0,  # bought back higher than sold
        })
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,  # sold at $3000 avg
            short_average_sell_price=3000.0,
        )

        trade, profit_quote, profit_pct = await execute_buy_close_short(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="BTC-USD",
            position=position,
            current_price=3200.0,
        )

        assert trade is not None
        # Loss: sold for 1500, bought back for 0.5 * 3200 = 1600, loss = -100
        assert profit_quote == pytest.approx(-100.0)
        assert profit_pct < 0
        assert position.status == "closed"

    @pytest.mark.asyncio
    async def test_close_short_exchange_error_no_order_id_raises(self):
        """Failure: exchange returns no order_id on close-short buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        tc.buy = AsyncMock(return_value={
            "success_response": {"order_id": ""},
            "error_response": {"message": "Rejected", "error_details": "No funds"},
        })
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
        )

        with pytest.raises(ValueError, match="Close-short buy failed"):
            await execute_buy_close_short(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                product_id="BTC-USD",
                position=position,
                current_price=2800.0,
            )


class TestReconcileCloseShortFill:
    """Close-short fill reconciliation must wait for a TERMINAL order status
    before recording — a mid-fill partial would book the short closed while the
    buy-back keeps filling (the v3.11.6 fill bug, on the short side)."""

    @pytest.mark.asyncio
    async def test_waits_for_terminal_status_then_returns_full_fill(self):
        tc = AsyncMock()
        tc.get_order.side_effect = [
            # Still filling: partial, non-terminal
            {"filled_size": "0.001", "filled_value": "30.0",
             "average_filled_price": "30000.0", "total_fees": "0.15", "status": "OPEN"},
            # Terminal: full fill
            {"filled_size": "0.002", "filled_value": "60.0",
             "average_filled_price": "30000.0", "total_fees": "0.30", "status": "FILLED"},
        ]
        with patch("app.trading_engine.fill_reconciler.asyncio.sleep", new_callable=AsyncMock):
            filled, quote, price, fee = await _reconcile_close_short_fill(tc, "ord-1")
        assert filled == pytest.approx(0.002)
        assert quote == pytest.approx(60.0)
        assert tc.get_order.call_count == 2

    @pytest.mark.asyncio
    async def test_terminal_first_attempt_returns_immediately(self):
        tc = AsyncMock()
        tc.get_order.return_value = {
            "filled_size": "0.002", "filled_value": "60.0",
            "average_filled_price": "30000.0", "total_fees": "0.30", "status": "FILLED"}
        filled, quote, price, fee = await _reconcile_close_short_fill(tc, "ord-2")
        assert filled == pytest.approx(0.002)
        tc.get_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_missing_status_accepts_first_fill_backcompat(self):
        tc = AsyncMock()
        tc.get_order.return_value = {
            "filled_size": "0.002", "filled_value": "60.0",
            "average_filled_price": "30000.0", "total_fees": "0.30"}
        filled, quote, price, fee = await _reconcile_close_short_fill(tc, "ord-3")
        assert filled == pytest.approx(0.002)
        tc.get_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_never_fills_raises(self):
        tc = AsyncMock()
        tc.get_order.return_value = {
            "filled_size": "0", "filled_value": "0",
            "average_filled_price": "0", "total_fees": "0", "status": "OPEN"}
        with patch("app.trading_engine.fill_reconciler.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(ValueError, match="Failed to fetch fill data"):
                await _reconcile_close_short_fill(tc, "ord-4")


class TestExecuteBuyCloseShortUnconfirmed:
    """H (sweep #4): a zero/unconfirmed close-short fill must NOT book the position
    closed (mirrors the long-close sell_fill_is_complete guard)."""

    @pytest.mark.asyncio
    async def test_zero_fill_does_not_book_close_short(self):
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
            short_average_sell_price=3000.0,
        )
        # Reconciler reports a zero fill — the guard must refuse to book the close.
        with patch(
            "app.trading_engine.buy_executor_close_short._reconcile_close_short_fill",
            AsyncMock(return_value=(0.0, 0.0, 0.0, 0.0)),
        ):
            with pytest.raises(ValueError, match="unconfirmed"):
                await execute_buy_close_short(
                    db=db,
                    exchange=exchange,
                    trading_client=tc,
                    bot=bot,
                    product_id="BTC-USD",
                    position=position,
                    current_price=2800.0,
                )
        assert position.status != "closed"


class TestCancelSafeBuyFinalize:
    """Watchdog-cancellation safety: a cancel landing after the exchange order
    exists must not orphan it (the trade record still commits), and buy paths
    defer when the pair time budget can't cover a safe finalize."""

    @pytest.mark.asyncio
    async def test_cancel_after_order_placed_still_books_trade(self):
        """The money test: cancel mid fill-reconcile → Trade committed anyway,
        CancelledError still propagates to the caller."""
        import asyncio

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position()
        entry_authorization = MagicMock(
            stable_order_identity="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
        )
        entry_authorization.begin_submission = AsyncMock()
        entry_authorization.finish_booked = AsyncMock()

        buy_returned = asyncio.Event()

        async def _buy(**_kwargs):
            buy_returned.set()
            return {"success_response": {"order_id": "order-abc-123"}, "error_response": {}}

        tc.buy = AsyncMock(side_effect=_buy)

        async def _slow_get_order(_order_id):
            await asyncio.sleep(0.05)  # cancellation lands during reconcile
            return {
                "filled_size": "1.0",
                "filled_value": "3000.0",
                "average_filled_price": "3000.0",
                "total_fees": "4.5",
            }

        exchange.get_order = AsyncMock(side_effect=_slow_get_order)

        task = asyncio.create_task(execute_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="ETH-USD",
            position=position,
            quote_amount=100.0,
            current_price=3000.0,
            trade_type="initial",
            entry_authorization=entry_authorization,
        ))
        await buy_returned.wait()
        await asyncio.sleep(0)  # let execute_buy advance into fill reconcile
        task.cancel()           # pair/bot watchdog fires

        with pytest.raises(asyncio.CancelledError):
            await task

        # Despite the cancellation, the live order was booked to the DB.
        db.add.assert_called()
        db.commit.assert_awaited()
        assert position.total_base_acquired == 1.0
        assert position.total_quote_spent == 3000.0
        entry_authorization.begin_submission.assert_awaited_once_with()
        entry_authorization.finish_booked.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_exhausted_pair_budget_defers_market_buy(self):
        """Expired pair deadline → buy raises 'deferred' BEFORE any exchange call."""
        import asyncio

        from app.trading_engine.cancel_safe import pair_deadline_ctx

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()

        loop = asyncio.get_running_loop()
        token = pair_deadline_ctx.set(loop.time() + 1.0)  # < finalize reserve
        try:
            with pytest.raises(ValueError, match="deferred"):
                await execute_buy(
                    db=db,
                    exchange=exchange,
                    trading_client=tc,
                    bot=_make_bot(),
                    product_id="ETH-USD",
                    position=_make_position(),
                    quote_amount=100.0,
                    current_price=3000.0,
                    trade_type="initial",
                )
        finally:
            pair_deadline_ctx.reset(token)

        tc.buy.assert_not_awaited()
        tc.buy_limit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_exhausted_pair_budget_defers_limit_buy(self):
        import asyncio

        from app.trading_engine.cancel_safe import pair_deadline_ctx

        db = _make_db()
        tc = _make_trading_client()

        loop = asyncio.get_running_loop()
        token = pair_deadline_ctx.set(loop.time() + 1.0)
        try:
            with pytest.raises(ValueError, match="deferred"):
                await execute_limit_buy(
                    db=db,
                    exchange=_make_exchange(),
                    trading_client=tc,
                    bot=_make_bot(),
                    product_id="ETH-USD",
                    position=_make_position(),
                    quote_amount=100.0,
                    limit_price=2900.0,
                    trade_type="safety_order_1",
                )
        finally:
            pair_deadline_ctx.reset(token)

        tc.buy_limit.assert_not_awaited()


class TestCancelSafeLimitBuyAndCloseShortFinalize:
    """Cancel-injection coverage for the two remaining run_order_finalize spans:
    limit buy (placement → PendingOrder commit) and close-short (buy-back →
    position close booking)."""

    @pytest.mark.asyncio
    async def test_cancel_after_limit_buy_placed_still_records_pending_order(self):
        """A cancel landing between limit-order placement and the PendingOrder
        commit must not orphan the live resting order — the record still commits."""
        import asyncio

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        entry_authorization = MagicMock(
            stable_order_identity="01f6ac9e-bb14-5d61-b4f0-98d6ba3f5082",
        )
        entry_authorization.begin_submission = AsyncMock()
        entry_authorization.finish_booked = AsyncMock()

        placed = asyncio.Event()

        async def _buy_limit(**_kwargs):
            placed.set()
            return {"success_response": {"order_id": "limit-order-456"}}

        tc.buy_limit = AsyncMock(side_effect=_buy_limit)

        async def _slow_commit():
            await asyncio.sleep(0.05)  # cancellation lands before the commit finishes

        db.commit = AsyncMock(side_effect=_slow_commit)

        task = asyncio.create_task(execute_limit_buy(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=_make_bot(),
            product_id="ETH-USD",
            position=_make_position(),
            quote_amount=100.0,
            limit_price=2900.0,
            trade_type="safety_order_1",
            entry_authorization=entry_authorization,
        ))
        await placed.wait()
        await asyncio.sleep(0)
        task.cancel()  # pair/bot watchdog fires

        with pytest.raises(asyncio.CancelledError):
            await task

        # Despite the cancellation, the resting order was recorded.
        db.add.assert_called()
        pending = db.add.call_args[0][0]
        assert pending.order_id == "limit-order-456"
        assert pending.status == "pending"
        db.commit.assert_awaited()
        entry_authorization.begin_submission.assert_awaited_once_with()
        entry_authorization.finish_booked.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_cancel_after_close_short_placed_still_books_close(self):
        """The money test for close-short: cancel mid fill-reconcile → the coins
        were bought back on the exchange, so the position MUST still be booked
        closed (no stranded open short)."""
        import asyncio

        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        position = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
            short_average_sell_price=3000.0,
            strategy_config_snapshot={"take_profit_order_type": "market"},
        )

        buy_returned = asyncio.Event()

        async def _buy(**_kwargs):
            buy_returned.set()
            return {"success_response": {"order_id": "close-short-999"}, "error_response": {}}

        tc.buy = AsyncMock(side_effect=_buy)

        async def _slow_get_order(_order_id):
            await asyncio.sleep(0.05)  # cancellation lands during reconcile
            return {
                "filled_size": 0.5,
                "filled_value": 1400.0,
                "average_filled_price": 2800.0,
                "total_fees": 7.0,
            }

        tc.get_order = AsyncMock(side_effect=_slow_get_order)

        task = asyncio.create_task(execute_buy_close_short(
            db=db,
            exchange=exchange,
            trading_client=tc,
            bot=bot,
            product_id="BTC-USD",
            position=position,
            current_price=2800.0,
        ))
        await buy_returned.wait()
        await asyncio.sleep(0)
        task.cancel()  # pair/bot watchdog fires

        with pytest.raises(asyncio.CancelledError):
            await task

        # Despite the cancellation, the buy-back was booked and the short closed.
        assert position.status == "closed"
        db.commit.assert_awaited()


class TestReconcileCloseShortBackoff:
    """Close-short reconciliation must use the shared exponential backoff
    (was a divergent flat 3.0s loop — dedup sweep finding #3)."""

    @pytest.mark.asyncio
    async def test_retries_use_exponential_backoff(self):
        """Second attempt waits 0.5s (shared reconciler), not a flat 3.0s."""
        tc = _make_trading_client()
        tc.get_order = AsyncMock(side_effect=[
            {"filled_size": 0, "average_filled_price": 0, "status": "OPEN"},
            {"filled_size": 0.5, "filled_value": 1400.0,
             "average_filled_price": 2800.0, "total_fees": 7.0, "status": "FILLED"},
        ])

        sleeps = []

        async def _sleep(delay, *a, **k):
            sleeps.append(delay)

        with patch("app.trading_engine.fill_reconciler.asyncio.sleep", side_effect=_sleep):
            filled, quote, price, fee = await _reconcile_close_short_fill(tc, "ord-bo")

        assert filled == pytest.approx(0.5)
        assert sleeps and sleeps[0] == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_fill_without_filled_value_still_accepted(self):
        """Adapters that omit filled_value: quote is computed size*price
        (preserved pre-consolidation acceptance semantics)."""
        tc = _make_trading_client()
        tc.get_order = AsyncMock(return_value={
            "filled_size": 0.5, "filled_value": 0,
            "average_filled_price": 2800.0, "total_fees": 0, "status": "FILLED",
        })

        filled, quote, price, fee = await _reconcile_close_short_fill(tc, "ord-nv")
        assert filled == pytest.approx(0.5)
        assert quote == pytest.approx(1400.0)
        assert price == pytest.approx(2800.0)
