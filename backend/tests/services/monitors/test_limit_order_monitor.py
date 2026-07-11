"""
Tests for backend/app/services/monitors/limit_order_monitor.py

Tests the LimitOrderMonitor service that monitors pending limit orders
and updates positions when they fill.
"""

import pytest
from app.utils.timeutil import utcnow
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.monitors.limit_order_monitor import LimitOrderMonitor


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_position(**overrides):
    """Create a mock Position with sensible defaults."""
    pos = MagicMock()
    pos.id = overrides.get("id", 1)
    pos.bot_id = overrides.get("bot_id", 10)
    pos.user_id = overrides.get("user_id", 1)
    pos.product_id = overrides.get("product_id", "ETH-BTC")
    pos.status = overrides.get("status", "open")
    pos.limit_close_order_id = overrides.get("limit_close_order_id", "order-abc")
    pos.closing_via_limit = overrides.get("closing_via_limit", True)
    pos.total_quote_spent = overrides.get("total_quote_spent", 0.01)
    pos.total_base_acquired = overrides.get("total_base_acquired", 5.0)
    pos.total_quote_received = overrides.get("total_quote_received", None)
    pos.initial_quote_balance = overrides.get("initial_quote_balance", 0.01)
    pos.profit_quote = overrides.get("profit_quote", None)
    pos.profit_percentage = overrides.get("profit_percentage", None)
    pos.entry_fees_quote = overrides.get("entry_fees_quote", 0.0)
    pos.exit_fees_quote = overrides.get("exit_fees_quote", 0.0)
    pos.direction = overrides.get("direction", "long")
    pos.account_id = overrides.get("account_id", 5)
    pos.get_quote_currency = MagicMock(return_value=overrides.get("quote_currency", "BTC"))
    return pos


def _make_pending_order(**overrides):
    """Create a mock PendingOrder with sensible defaults."""
    po = MagicMock()
    po.order_id = overrides.get("order_id", "order-abc")
    po.position_id = overrides.get("position_id", 1)
    po.status = overrides.get("status", "pending")
    po.base_amount = overrides.get("base_amount", 5.0)
    po.filled_base_amount = overrides.get("filled_base_amount", None)
    po.filled_quote_amount = overrides.get("filled_quote_amount", None)
    po.remaining_base_amount = overrides.get("remaining_base_amount", None)
    po.filled_price = overrides.get("filled_price", None)
    po.limit_price = overrides.get("limit_price", 0.002)
    po.is_manual = overrides.get("is_manual", False)
    po.time_in_force = overrides.get("time_in_force", "gtc")
    po.created_at = overrides.get("created_at", utcnow() - timedelta(seconds=30))
    return po


# ---------------------------------------------------------------------------
# check_all_pending_limit_orders tests
# ---------------------------------------------------------------------------

class TestCheckAllPendingLimitOrders:
    """check_all_pending_limit_orders() groups positions by account so each
    exchange client is resolved once per account, not once per position."""

    def _exec_result(self, positions):
        result = MagicMock()
        result.scalars.return_value.all.return_value = positions
        return result

    @pytest.mark.asyncio
    async def test_one_client_lookup_per_account(self):
        """Happy path: 3 orders on 2 accounts → 2 client lookups, 3 applies."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        class SessionCtx:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, *_a):
                return False

        # snapshot rows: position_id, account_id, order_id, base, limit_price
        rows = [
            (1, 10, "o1", 1.0, 0.01),
            (2, 10, "o2", 1.0, 0.01),
            (3, 20, "o3", 1.0, 0.01),
        ]
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = rows
        read_session = MagicMock()
        read_session.execute = AsyncMock(return_value=snapshot_result)
        # client session per account (2) + read (1) — BoundSessionMaker reuses one
        # session when called via check_all_pending_limit_orders(db=...)
        db = MagicMock()
        db.execute = AsyncMock(return_value=snapshot_result)

        exchanges = {10: AsyncMock(), 20: AsyncMock()}
        for ex in exchanges.values():
            ex.get_order = AsyncMock(
                return_value={"status": "OPEN", "filled_size": "0", "filled_value": "0"}
            )

        async def client_for(_db, account_id):
            return exchanges[account_id]

        with patch.object(lom, "get_exchange_client_for_account", side_effect=client_for) as get_client, \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(db)

        assert get_client.await_count == 2
        assert {c.args[1] for c in get_client.await_args_list} == {10, 20}
        assert apply_polled.await_count == 3

    @pytest.mark.asyncio
    async def test_positions_without_account_are_skipped(self):
        """Edge case: snapshot rows with no account_id never enter the poll map."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        # account_id falsy → filtered out in _snapshot_pending_limit_orders
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = [(1, None, "o1", 1.0, 0.01)]
        db = MagicMock()
        db.execute = AsyncMock(return_value=snapshot_result)

        with patch.object(lom, "get_exchange_client_for_account", new_callable=AsyncMock) as get_client, \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(db)

        get_client.assert_not_awaited()
        apply_polled.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_account_without_client_skips_its_positions(self):
        """Failure case: no exchange client for an account → its orders skipped."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        rows = [
            (1, 10, "o1", 1.0, 0.01),
            (2, 20, "o2", 1.0, 0.01),
        ]
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = rows
        db = MagicMock()
        db.execute = AsyncMock(return_value=snapshot_result)

        async def client_for(_db, account_id):
            if account_id == 20:
                ex = AsyncMock()
                ex.get_order = AsyncMock(
                    return_value={"status": "OPEN", "filled_size": "0", "filled_value": "0"}
                )
                return ex
            return None

        with patch.object(lom, "get_exchange_client_for_account", side_effect=client_for), \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(db)

        assert apply_polled.await_count == 1
        assert apply_polled.await_args.args[1].order_id == "o2"

    @pytest.mark.asyncio
    async def test_scoped_path_polls_exchange_after_read_session_exits(self):
        """Session-scoped path closes the snapshot transaction before polling exchange."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        state = {"read_exited": False}

        class SessionCtx:
            def __init__(self, session, *, mark_read=False):
                self.session = session
                self.mark_read = mark_read

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, *_args):
                if self.mark_read:
                    state["read_exited"] = True
                return False

        snapshot_result = MagicMock()
        snapshot_result.all.return_value = [(1, 10, "order-abc", 5.0, 0.002)]
        read_session = MagicMock()
        read_session.execute = AsyncMock(return_value=snapshot_result)
        client_session = MagicMock()
        sessions = [SessionCtx(read_session, mark_read=True), SessionCtx(client_session)]

        def session_maker():
            return sessions.pop(0)

        exchange = AsyncMock()

        async def _get_order(order_id):
            assert state["read_exited"] is True
            return {"status": "OPEN", "filled_size": "0", "filled_value": "0"}

        exchange.get_order = AsyncMock(side_effect=_get_order)

        with patch.object(lom, "get_exchange_client_for_account", AsyncMock(return_value=exchange)), \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(session_maker=session_maker)

        exchange.get_order.assert_awaited_once_with("order-abc")
        apply_polled.assert_awaited_once()
        assert sessions == []

    @pytest.mark.asyncio
    async def test_scoped_path_polls_multiple_orders_in_parallel(self):
        """Multiple pending limit closes → N get_order calls; poll overlap > 1."""
        import asyncio
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        class SessionCtx:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, *_args):
                return False

        # (position_id, account_id, order_id, base_amount, limit_price)
        rows = [
            (1, 10, "order-a", 1.0, 0.01),
            (2, 10, "order-b", 2.0, 0.02),
            (3, 10, "order-c", 3.0, 0.03),
        ]
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = rows
        read_session = MagicMock()
        read_session.execute = AsyncMock(return_value=snapshot_result)
        client_session = MagicMock()
        sessions = [SessionCtx(read_session), SessionCtx(client_session)]

        def session_maker():
            return sessions.pop(0)

        in_flight = 0
        max_in_flight = 0
        lock = asyncio.Lock()

        async def _get_order(order_id):
            nonlocal in_flight, max_in_flight
            async with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.05)
            async with lock:
                in_flight -= 1
            return {"status": "OPEN", "filled_size": "0", "filled_value": "0"}

        exchange = AsyncMock()
        exchange.get_order = AsyncMock(side_effect=_get_order)

        with patch.object(lom, "get_exchange_client_for_account", AsyncMock(return_value=exchange)), \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(session_maker=session_maker)

        assert exchange.get_order.await_count == 3
        assert apply_polled.await_count == 3
        assert max_in_flight > 1, "expected concurrent get_order polls under semaphore"

    @pytest.mark.asyncio
    async def test_scoped_path_one_get_order_failure_still_applies_others(self):
        """One exchange poll failure must not block apply for successful polls."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        class SessionCtx:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, *_args):
                return False

        rows = [
            (1, 10, "order-ok", 1.0, 0.01),
            (2, 10, "order-bad", 2.0, 0.02),
            (3, 10, "order-ok2", 3.0, 0.03),
        ]
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = rows
        read_session = MagicMock()
        read_session.execute = AsyncMock(return_value=snapshot_result)
        sessions = [SessionCtx(read_session), SessionCtx(MagicMock())]

        def session_maker():
            return sessions.pop(0)

        async def _get_order(order_id):
            if order_id == "order-bad":
                raise RuntimeError("exchange down")
            return {"status": "OPEN", "filled_size": "0", "filled_value": "0"}

        exchange = AsyncMock()
        exchange.get_order = AsyncMock(side_effect=_get_order)

        with patch.object(lom, "get_exchange_client_for_account", AsyncMock(return_value=exchange)), \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(session_maker=session_maker)

        applied_ids = {call.args[1].order_id for call in apply_polled.await_args_list}
        assert applied_ids == {"order-ok", "order-ok2"}

    @pytest.mark.asyncio
    async def test_scoped_path_paper_orders_skip_exchange_get_order(self):
        """paper-* limit closes synthesize fill data without exchange.get_order."""
        from app.services.monitors import limit_order_snapshot as lom
        from app.services.monitors.limit_order_snapshot import check_all_pending_limit_orders

        class SessionCtx:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, *_args):
                return False

        rows = [(1, 10, "paper-xyz", 5.0, 0.002)]
        snapshot_result = MagicMock()
        snapshot_result.all.return_value = rows
        read_session = MagicMock()
        read_session.execute = AsyncMock(return_value=snapshot_result)
        sessions = [SessionCtx(read_session), SessionCtx(MagicMock())]

        def session_maker():
            return sessions.pop(0)

        exchange = AsyncMock()
        exchange.get_order = AsyncMock()

        with patch.object(lom, "get_exchange_client_for_account", AsyncMock(return_value=exchange)), \
             patch.object(lom, "_apply_polled_limit_order", new_callable=AsyncMock) as apply_polled:
            await check_all_pending_limit_orders(session_maker=session_maker)

        exchange.get_order.assert_not_awaited()
        apply_polled.assert_awaited_once()
        order_data = apply_polled.await_args.args[3]
        assert order_data["status"] == "FILLED"

    @pytest.mark.asyncio
    async def test_apply_polled_limit_order_refreshes_paper_exchange_in_write_session(self):
        """Paper clients hold DB session refs, so write phase must re-resolve them."""
        from app.services.monitors import limit_order_snapshot as lom

        snapshot = lom.PendingLimitOrderSnapshot(
            position_id=1, account_id=10, order_id="paper-abc", base_amount=5.0, limit_price=0.002,
        )
        position_result = MagicMock()
        position_result.scalar_one_or_none.return_value = _make_position(id=1, account_id=10)
        write_session = MagicMock()
        write_session.execute = AsyncMock(return_value=position_result)

        class SessionCtx:
            async def __aenter__(self):
                return write_session

            async def __aexit__(self, *_args):
                return False

        paper_exchange = MagicMock()
        paper_exchange.is_paper_trading = MagicMock(return_value=True)
        refreshed_exchange = MagicMock()

        with patch.object(
            lom, "get_exchange_client_for_account", AsyncMock(return_value=refreshed_exchange),
        ) as get_client, patch.object(
            LimitOrderMonitor, "check_single_position_limit_order", new_callable=AsyncMock,
        ):
            await lom._apply_polled_limit_order(
                lambda: SessionCtx(), snapshot, paper_exchange,
                {"status": "FILLED", "filled_size": "5.0", "filled_value": "0.01"},
            )

        get_client.assert_awaited_once_with(write_session, 10)


# ---------------------------------------------------------------------------
# _get_bot_name cache tests
# ---------------------------------------------------------------------------

class TestGetBotNameCache:
    """Bot display names are fetched once per monitor instance, not per fill."""

    def _name_result(self, name):
        result = MagicMock()
        result.scalars.return_value.first.return_value = name
        return result

    @pytest.mark.asyncio
    async def test_repeated_lookups_query_once(self):
        """Happy path: same bot_id twice → one SELECT."""
        db = MagicMock()
        db.execute = AsyncMock(return_value=self._name_result("My Bot"))
        monitor = LimitOrderMonitor(db, MagicMock())

        assert await monitor._get_bot_name(10) == "My Bot"
        assert await monitor._get_bot_name(10) == "My Bot"
        assert db.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_none_bot_id_skips_query(self):
        """Edge case: positions without a bot never hit the database."""
        db = MagicMock()
        db.execute = AsyncMock()
        monitor = LimitOrderMonitor(db, MagicMock())

        assert await monitor._get_bot_name(None) is None
        db.execute.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_distinct_bots_query_independently(self):
        """Failure-avoidance: the cache must not leak one bot's name to another."""
        db = MagicMock()
        db.execute = AsyncMock(side_effect=[
            self._name_result("Bot A"), self._name_result("Bot B"),
        ])
        monitor = LimitOrderMonitor(db, MagicMock())

        assert await monitor._get_bot_name(1) == "Bot A"
        assert await monitor._get_bot_name(2) == "Bot B"
        assert db.execute.await_count == 2


# ---------------------------------------------------------------------------
# check_single_position_limit_order tests
# ---------------------------------------------------------------------------

class TestCheckSinglePositionLimitOrder:
    """Tests for LimitOrderMonitor.check_single_position_limit_order()."""

    @pytest.mark.asyncio
    async def test_no_order_id_returns_early(self):
        """Edge case: position has no limit_close_order_id."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position(limit_close_order_id=None)

        await monitor.check_single_position_limit_order(position)

        # Should not query DB or exchange
        db.execute.assert_not_awaited()
        exchange.get_order.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_pending_order_in_db_returns_early(self):
        """Edge case: no PendingOrder record found for the order ID."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()

        await monitor.check_single_position_limit_order(position)

        exchange.get_order.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_filled_order_triggers_completion(self):
        """Happy path: FILLED order triggers _process_order_completion."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_order = AsyncMock(return_value={
            "status": "FILLED",
            "filled_size": "5.0",
            "filled_value": "0.012",
        })

        monitor = LimitOrderMonitor(db, exchange)
        with patch.object(monitor, '_process_order_completion', new_callable=AsyncMock) as mock_complete:
            position = _make_position()
            await monitor.check_single_position_limit_order(position)
            mock_complete.assert_awaited_once_with(position, pending_order, exchange.get_order.return_value, "FILLED")

    @pytest.mark.asyncio
    async def test_open_order_checks_partial_fills_and_bid_fallback(self):
        """Happy path: OPEN order triggers partial fill check and bid fallback."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        order_data = {
            "status": "OPEN",
            "filled_size": "0",
            "filled_value": "0",
        }
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_order = AsyncMock(return_value=order_data)

        monitor = LimitOrderMonitor(db, exchange)
        with patch.object(monitor, '_process_partial_fills', new_callable=AsyncMock) as mock_partial, \
             patch.object(monitor, '_check_bid_fallback', new_callable=AsyncMock) as mock_fallback:
            position = _make_position()
            await monitor.check_single_position_limit_order(position)
            mock_partial.assert_awaited_once()
            mock_fallback.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_exchange_returns_none_order_data(self):
        """Failure: exchange returns None for order data."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_order = AsyncMock(return_value=None)

        monitor = LimitOrderMonitor(db, exchange)
        position = _make_position()

        # Should not raise
        await monitor.check_single_position_limit_order(position)


# ---------------------------------------------------------------------------
# _process_partial_fills tests
# ---------------------------------------------------------------------------

class TestProcessPartialFills:
    """Tests for LimitOrderMonitor._process_partial_fills()."""

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_new_partial_fill_creates_trade(self, mock_ws):
        """Happy path: new partial fill detected, trade created."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        # Provide a result object for the bot-name lookup used to enrich notifications.
        bot_name_result = MagicMock()
        bot_name_result.scalars.return_value.first.return_value = "TestBot"
        db.execute = AsyncMock(return_value=bot_name_result)
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position(total_quote_received=None, total_quote_spent=0.01)
        pending_order = _make_pending_order(
            base_amount=5.0,
            filled_base_amount=0,  # No prior fills
        )

        order_data = {
            "filled_size": "2.5",
            "filled_value": "0.005",
        }

        mock_ws.broadcast_order_fill = AsyncMock()

        await monitor._process_partial_fills(position, pending_order, order_data)

        # Trade should have been added
        db.add.assert_called_once()
        trade = db.add.call_args[0][0]
        assert trade.side == "sell"
        assert trade.base_amount == pytest.approx(2.5)
        assert trade.trade_type == "limit_close_partial"

        # Pending order should be updated
        assert pending_order.filled_base_amount == pytest.approx(2.5)
        assert pending_order.status == "partially_filled"
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_no_new_fills_does_not_create_trade(self, mock_ws):
        """Edge case: filled_size unchanged from previous check."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(
            base_amount=5.0,
            filled_base_amount=2.5,  # Already recorded
        )

        order_data = {
            "filled_size": "2.5",  # Same as before
            "filled_value": "0.005",
        }

        await monitor._process_partial_fills(position, pending_order, order_data)

        # No trade should be added
        db.add.assert_not_called()

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_zero_filled_size_does_nothing(self, mock_ws):
        """Edge case: zero filled size, no action taken."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(filled_base_amount=0)

        order_data = {
            "filled_size": "0",
            "filled_value": "0",
        }

        await monitor._process_partial_fills(position, pending_order, order_data)

        db.add.assert_not_called()
        db.commit.assert_not_awaited()


# ---------------------------------------------------------------------------
# _check_bid_fallback tests
# ---------------------------------------------------------------------------

class TestCheckBidFallback:
    """Tests for LimitOrderMonitor._check_bid_fallback()."""

    @pytest.mark.asyncio
    async def test_manual_order_skips_fallback(self):
        """Edge case: manual orders should never be auto-adjusted."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(is_manual=True)

        await monitor._check_bid_fallback(position, pending_order, {"filled_size": "0"})

        # Should not query exchange for ticker
        exchange.get_ticker.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fallback_not_enabled_returns_early(self):
        """Edge case: limit_order_fallback_enabled is False."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(
            created_at=utcnow() - timedelta(seconds=120),
        )

        # Mock bot query
        mock_bot = MagicMock()
        mock_bot.strategy_config = {"limit_order_fallback_enabled": False}
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(return_value=mock_result)

        await monitor._check_bid_fallback(position, pending_order, {"filled_size": "0"})

        exchange.get_ticker.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fallback_skipped_when_not_timed_out(self):
        """Edge case: order not yet timed out."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(
            created_at=utcnow() - timedelta(seconds=10),  # Only 10 seconds
        )

        mock_bot = MagicMock()
        mock_bot.strategy_config = {"limit_order_fallback_enabled": True, "limit_order_timeout_seconds": 60}
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(return_value=mock_result)

        position.strategy_config_snapshot = {"min_profit_for_conditions": 0.5}

        await monitor._check_bid_fallback(position, pending_order, {"filled_size": "0"})

        exchange.get_ticker.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fallback_skipped_for_partially_filled_order(self):
        """Edge case: partially filled order should not be adjusted."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(
            created_at=utcnow() - timedelta(seconds=120),
        )

        mock_bot = MagicMock()
        mock_bot.strategy_config = {"limit_order_fallback_enabled": True, "limit_order_timeout_seconds": 60}
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(return_value=mock_result)

        position.strategy_config_snapshot = {"min_profit_for_conditions": 0.5}

        order_data = {"filled_size": "1.0"}  # Partially filled
        await monitor._check_bid_fallback(position, pending_order, order_data)

        exchange.get_ticker.assert_not_awaited()


# ---------------------------------------------------------------------------
# _process_order_completion tests
# ---------------------------------------------------------------------------

class TestProcessOrderCompletion:
    """Tests for LimitOrderMonitor._process_order_completion()."""

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_filled_order_closes_position(self, mock_ws):
        """Happy path: FILLED order closes position and calculates profit."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        monitor = LimitOrderMonitor(db, exchange)

        mock_ws.broadcast_order_fill = AsyncMock()

        position = _make_position(
            total_quote_spent=0.01,
            total_quote_received=None,
            total_base_acquired=5.0,
            quote_currency="BTC",
        )
        pending_order = _make_pending_order(filled_base_amount=0)

        order_data = {
            "filled_size": "5.0",
            "filled_value": "0.012",
        }

        # Mock the bot query for returning reserved balance
        mock_bot = MagicMock()
        mock_bot.reserved_btc_balance = 0.05
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(return_value=mock_result)

        await monitor._process_order_completion(position, pending_order, order_data, "FILLED")

        assert position.status == "closed"
        assert position.closing_via_limit is False
        assert position.limit_close_order_id is None
        assert pending_order.status == "filled"
        assert position.profit_quote == pytest.approx(0.002)  # 0.012 - 0.01
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_filled_usd_pair_sets_profit_usd(self, mock_ws):
        """USD/USDC limit-close must set profit_usd (= profit_quote) so the close
        is counted by win-rate stats — previously only BTC pairs set it."""
        db = AsyncMock()
        db.add = MagicMock()
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)
        monitor = LimitOrderMonitor(db, exchange)
        mock_ws.broadcast_order_fill = AsyncMock()

        position = _make_position(
            product_id="SOL-USD",
            total_quote_spent=100.0,
            total_quote_received=None,
            total_base_acquired=1.0,
            quote_currency="USD",
        )
        pending_order = _make_pending_order(filled_base_amount=0)
        order_data = {"filled_size": "1.0", "filled_value": "150.0"}

        mock_bot = MagicMock()
        mock_bot.reserved_usd_balance = 0.0
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(return_value=mock_result)

        await monitor._process_order_completion(position, pending_order, order_data, "FILLED")

        assert position.status == "closed"
        assert position.profit_quote == pytest.approx(50.0)   # 150 - 100
        assert position.profit_usd == pytest.approx(50.0)     # USD pair → quote == USD
        exchange.get_btc_usd_price.assert_not_called()

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_cancelled_order_resets_position_flags(self, mock_ws):
        """Happy path: CANCELLED order resets closing flags."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order()

        order_data = {"filled_size": "0", "filled_value": "0"}

        await monitor._process_order_completion(position, pending_order, order_data, "CANCELLED")

        assert position.closing_via_limit is False
        assert position.limit_close_order_id is None
        assert pending_order.status == "canceled"
        assert pending_order.canceled_at is not None
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_expired_order_resets_position_flags(self, mock_ws):
        """Happy path: EXPIRED order also resets flags."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order()

        order_data = {"filled_size": "0", "filled_value": "0"}

        await monitor._process_order_completion(position, pending_order, order_data, "EXPIRED")

        assert position.closing_via_limit is False
        assert pending_order.status == "expired"
        db.commit.assert_awaited()


# ---------------------------------------------------------------------------
# _cancel_and_replace_order tests
# ---------------------------------------------------------------------------

class TestCancelAndReplaceOrder:
    """Tests for LimitOrderMonitor._cancel_and_replace_order()."""

    @pytest.mark.asyncio
    async def test_successful_cancel_and_replace(self):
        """Happy path: cancel succeeds, new order placed at bid."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.cancel_order = AsyncMock(return_value={"success": True})
        exchange.get_order = AsyncMock(return_value={"status": "CANCELLED", "filled_size": "0"})
        exchange.create_limit_order = AsyncMock(return_value={
            "success_response": {"order_id": "new-order-999"},
        })
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position(total_base_acquired=5.0)
        pending_order = _make_pending_order(
            remaining_base_amount=5.0,
            base_amount=5.0,
        )

        await monitor._cancel_and_replace_order(position, pending_order, "0.0025", 0.0025)

        exchange.cancel_order.assert_awaited_once()
        exchange.create_limit_order.assert_awaited_once()
        assert pending_order.order_id == "new-order-999"
        assert pending_order.limit_price == pytest.approx(0.0025)
        assert position.limit_close_order_id == "new-order-999"
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    async def test_cancel_fails_raises_exception(self):
        """Failure: cancel returns failure, raises exception."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.cancel_order = AsyncMock(return_value={"success": False, "error": "not found"})
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(remaining_base_amount=5.0)

        with pytest.raises(Exception, match="Cancel failed"):
            await monitor._cancel_and_replace_order(position, pending_order, "0.0025", 0.0025)

    @pytest.mark.asyncio
    async def test_replacement_failure_clears_limit_flags(self):
        """Failure: replacement order fails, position flags cleared for re-evaluation."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.cancel_order = AsyncMock(return_value={"success": True})
        exchange.get_order = AsyncMock(return_value={"status": "CANCELLED", "filled_size": "0"})
        exchange.create_limit_order = AsyncMock(side_effect=Exception("API timeout"))
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(remaining_base_amount=5.0)

        with pytest.raises(Exception, match="API timeout"):
            await monitor._cancel_and_replace_order(position, pending_order, "0.0025", 0.0025)

        assert position.closing_via_limit is False
        assert position.limit_close_order_id is None
        assert pending_order.status == "canceled"

    @pytest.mark.asyncio
    @patch.object(LimitOrderMonitor, '_process_order_completion', new_callable=AsyncMock)
    async def test_cancel_detects_filled_order(self, mock_complete):
        """Edge case: cancelled order was actually filled between check and cancel."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.cancel_order = AsyncMock(return_value={"success": True})
        exchange.get_order = AsyncMock(return_value={
            "status": "FILLED",
            "filled_size": "5.0",
            "filled_value": "0.012",
        })
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position()
        pending_order = _make_pending_order(remaining_base_amount=5.0)

        await monitor._cancel_and_replace_order(position, pending_order, "0.0025", 0.0025)

        # Should process as fill, not place a new order
        mock_complete.assert_awaited_once()
        exchange.create_limit_order.assert_not_awaited()


# ---------------------------------------------------------------------------
# Paper order auto-resolution tests
# ---------------------------------------------------------------------------

class TestPaperOrderAutoResolution:
    """Tests for automatic resolution of paper trading orders."""

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_paper_order_auto_resolved_as_filled(self, mock_ws):
        """Happy path: paper order detected and auto-resolved via _process_order_completion."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order(
            order_id="paper-abc123",
            base_amount=5.0,
            limit_price=0.002,
            filled_base_amount=0,
        )
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        mock_ws.broadcast_order_fill = AsyncMock()

        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position(
            limit_close_order_id="paper-abc123",
            total_quote_spent=0.01,
            total_base_acquired=5.0,
            total_quote_received=None,
        )

        # Mock bot query for reserved balance return
        mock_bot = MagicMock()
        mock_bot.reserved_btc_balance = 0.05
        bot_result = MagicMock()
        bot_result.scalars.return_value.first.return_value = mock_bot
        db.execute = AsyncMock(side_effect=[mock_result, bot_result])

        await monitor.check_single_position_limit_order(position)

        # Should NOT call exchange.get_order (paper orders skip exchange check)
        exchange.get_order.assert_not_awaited()

        # Position should be closed
        assert position.status == "closed"
        assert position.closing_via_limit is False
        assert position.limit_close_order_id is None

        # Pending order should be filled
        assert pending_order.status == "filled"

    @pytest.mark.asyncio
    async def test_real_order_not_auto_resolved(self):
        """Edge case: real order (no paper- prefix) goes through normal flow."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order(order_id="real-order-123")
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_order = AsyncMock(return_value={
            "status": "OPEN",
            "filled_size": "0",
            "filled_value": "0",
        })

        monitor = LimitOrderMonitor(db, exchange)
        with patch.object(monitor, '_process_partial_fills', new_callable=AsyncMock), \
             patch.object(monitor, '_check_bid_fallback', new_callable=AsyncMock):
            position = _make_position(limit_close_order_id="real-order-123")
            await monitor.check_single_position_limit_order(position)

            # SHOULD call exchange.get_order for real orders
            exchange.get_order.assert_awaited_once_with("real-order-123")

    @pytest.mark.asyncio
    @patch('app.services.monitors.limit_order_monitor.broadcast_backend')
    async def test_paper_order_uses_limit_price_for_fill(self, mock_ws):
        """Paper order auto-resolution uses limit_price * base_amount as fill value."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        pending_order = _make_pending_order(
            order_id="paper-xyz",
            base_amount=10.0,
            limit_price=0.003,
            filled_base_amount=0,
        )
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = pending_order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
        mock_ws.broadcast_order_fill = AsyncMock()

        monitor = LimitOrderMonitor(db, exchange)
        with patch.object(monitor, '_process_order_completion', new_callable=AsyncMock) as mock_complete:
            position = _make_position(
                limit_close_order_id="paper-xyz",
                total_base_acquired=10.0,
            )
            await monitor.check_single_position_limit_order(position)

            # Should call _process_order_completion with synthetic data
            mock_complete.assert_awaited_once()
            call_args = mock_complete.call_args
            order_data = call_args[0][2]  # Third positional arg
            assert float(order_data["filled_size"]) == pytest.approx(10.0)
            assert float(order_data["filled_value"]) == pytest.approx(0.03)  # 10.0 * 0.003
            assert call_args[0][3] == "FILLED"

    @pytest.mark.asyncio
    async def test_paper_order_no_pending_record_clears_flags(self):
        """Edge case: paper order with no PendingOrder record still returns early."""
        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None  # No pending order
        db.execute = AsyncMock(return_value=mock_result)

        exchange = AsyncMock()
        exchange.is_paper_trading = MagicMock(return_value=False)  # sync method on the real client
        monitor = LimitOrderMonitor(db, exchange)

        position = _make_position(limit_close_order_id="paper-missing")
        await monitor.check_single_position_limit_order(position)

        # Should return early (no pending order)
        exchange.get_order.assert_not_awaited()


# ---------------------------------------------------------------------------
# sweep_orphaned_pending_orders tests
# ---------------------------------------------------------------------------

class TestSweepOrphanedPendingOrders:
    """Tests for the sweep_orphaned_pending_orders function."""

    @pytest.mark.asyncio
    async def test_sweep_marks_orphaned_records(self):
        """Happy path: pending orders with closed positions get marked orphaned."""
        from app.services.monitors.limit_order_snapshot import sweep_orphaned_pending_orders

        po1 = _make_pending_order(order_id="order-1", status="pending")
        po2 = _make_pending_order(order_id="order-2", status="pending")

        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        mock_result = MagicMock()
        # Return tuples of (PendingOrder, position_status)
        mock_result.all.return_value = [(po1, "closed"), (po2, "cancelled")]
        db.execute = AsyncMock(return_value=mock_result)

        count = await sweep_orphaned_pending_orders(db)

        assert count == 2
        assert po1.status == "orphaned"
        assert po2.status == "orphaned"
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sweep_no_orphans_found(self):
        """Edge case: no orphaned records, nothing to clean up."""
        from app.services.monitors.limit_order_snapshot import sweep_orphaned_pending_orders

        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        mock_result = MagicMock()
        mock_result.all.return_value = []
        db.execute = AsyncMock(return_value=mock_result)

        count = await sweep_orphaned_pending_orders(db)

        assert count == 0
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sweep_handles_db_error(self):
        """Failure: DB error is caught and logged, does not raise."""
        from app.services.monitors.limit_order_snapshot import sweep_orphaned_pending_orders

        db = AsyncMock()
        db.add = MagicMock()  # .add is sync — AsyncMock leaks an unawaited coroutine
        db.execute = AsyncMock(side_effect=Exception("DB connection error"))

        count = await sweep_orphaned_pending_orders(db)

        assert count == 0
