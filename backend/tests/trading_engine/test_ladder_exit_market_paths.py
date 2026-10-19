"""Every market-exit path clears resting ladder steps through ``prepare_market_exit`` (real db_session).

Per path: (a) fully filled ladder -> no market sell, real booked P&L; (b) partially filled -> sell the
remaining base only; (c) cancel failure -> sell only unreserved base / hold. Plus the concurrent-booking
race, rollback-on-failure and leftover-step cleanup.
"""

import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import set_committed_value

from app.models import PendingOrder, Position
from app.position_routers import panic_sell_router as psr
from app.services import pending_order_cancel as poc
from app.trading_engine import ladder_exit, position_close_service as pcs
from app.trading_engine.ladder_exit import (
    exit_size_override, has_active_ladder, prepare_market_exit, reconcile_ladder_order,
)
from app.trading_engine.signal_processor import _shared
from tests.trading_engine.test_ladder_exit import _place, _seed, _StrictClient
from tests.trading_engine.test_ladder_exit_smoke import _fill, _trades

MINS_OK = patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                new_callable=AsyncMock, return_value=True)
NO_SLEEP = patch("app.services.pending_order_cancel.asyncio.sleep", new_callable=AsyncMock)


async def _ladder(db, fills=None, fail=()):
    """Seed a 3-step ladder on a strict client. fills {order_id: (size, status)}; fail = ids whose cancel raises."""
    _, account, bot, pos = await _seed(db)
    pos.strategy_config_snapshot, pos.direction, pos.product_type = {}, "long", "spot"
    cl = _StrictClient()
    await _place(db, bot, pos, cl)
    for oid, (size, status) in (fills or {}).items():
        cl.book[oid] = _fill(size, 1.01, status=status)

    for oid in ("s-1", "s-2", "s-3"):  # resting orders stay OPEN until cancelled
        cl.book.setdefault(oid, _fill(0, 1.01, status="OPEN"))
    cl.cancelled_ok = []

    async def cancel(oid):
        if oid in fail:
            raise RuntimeError("boom")
        cl.cancelled_ok.append(oid)
        if cl.book[oid]["status"] == "OPEN":
            cl.book[oid] = {**cl.book[oid], "status": "CANCELLED"}
        return True

    cl.cancel_order = cancel
    cl.get_current_price = AsyncMock(return_value=1.0)
    return account, bot, pos, cl


ALL_FILLED = {o: (100, "FILLED") for o in ("s-1", "s-2", "s-3")}
PARTIAL = {"s-1": (40, "OPEN")}


class TestConcurrentBooking:
    @pytest.mark.asyncio
    async def test_stale_second_reconcile_books_once_compare_and_set_alone(self, db_session):
        _, _, pos, cl = await _ladder(db_session)
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        data = _fill(100, 1.01)
        with MINS_OK:
            await reconcile_ladder_order(db_session, cl, pos, row, data)
            # a second session that loaded the row BEFORE the first committed: stale in-memory state
            set_committed_value(row, "filled_base_amount", 0.0)
            set_committed_value(row, "fills", [])
            with patch.object(ladder_exit, "_lock_and_refresh", new_callable=AsyncMock):
                assert await reconcile_ladder_order(db_session, cl, pos, row, data) is None
        assert len(await _trades(db_session, pos)) == 1

    @pytest.mark.asyncio
    async def test_stale_second_reconcile_books_once_with_locked_refresh(self, db_session):
        _, _, pos, cl = await _ladder(db_session)
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        data = _fill(100, 1.01)
        with MINS_OK:
            await reconcile_ladder_order(db_session, cl, pos, row, data)
            set_committed_value(row, "filled_base_amount", 0.0)
            assert await reconcile_ladder_order(db_session, cl, pos, row, data) is None
        assert len(await _trades(db_session, pos)) == 1
        assert pos.total_base_acquired == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_closed_position_books_nothing(self, db_session):
        _, _, pos, cl = await _ladder(db_session)
        pos.status = "closed"
        await db_session.commit()
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        with MINS_OK:
            assert await reconcile_ladder_order(db_session, cl, pos, row, _fill(100, 1.01)) is None
        assert await _trades(db_session, pos) == []


class TestPrepareMarketExit:
    @pytest.mark.asyncio
    async def test_all_filled_reports_closed(self, db_session):
        _, _, pos, cl = await _ladder(db_session, ALL_FILLED)
        with MINS_OK:
            closed, free = await prepare_market_exit(db_session, cl, pos)
        assert closed and free == 0.0 and pos.status == "closed" and len(await _trades(db_session, pos)) == 3

    @pytest.mark.asyncio
    async def test_partial_returns_full_remaining_base_no_override(self, db_session):
        _, _, pos, cl = await _ladder(db_session, PARTIAL)
        with MINS_OK:
            closed, free = await prepare_market_exit(db_session, cl, pos)
        assert not closed and free == pytest.approx(260) and exit_size_override(pos, free) is None

    @pytest.mark.asyncio
    async def test_cancel_failure_reserves_open_step(self, db_session):
        _, _, pos, cl = await _ladder(db_session, fail=("s-3",))
        with NO_SLEEP:
            closed, free = await prepare_market_exit(db_session, cl, pos)
        assert not closed and free == pytest.approx(200) and exit_size_override(pos, free) == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_all_cancel_fail_means_nothing_free(self, db_session):
        _, _, pos, cl = await _ladder(db_session, fail=("s-1", "s-2", "s-3"))
        with NO_SLEEP:
            _, free = await prepare_market_exit(db_session, cl, pos)
        assert free == 0.0


# ---------------------------------------------------------------- failsafe

def _failsafe_ctx(db, cl, bot):
    strategy = MagicMock()
    strategy.should_sell_failsafe = AsyncMock(return_value=(True, "failsafe"))
    bot.strategy_type = "ai_autonomous"
    return types.SimpleNamespace(db=db, exchange=cl, trading_client=MagicMock(), bot=bot,
                                 product_id="AVT-USD", current_price=1.0, strategy=strategy)


async def _run_failsafe(db, cl, bot, pos):
    sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
    with patch("app.trading_engine.position_manager.get_active_position", new_callable=AsyncMock,
               return_value=pos), \
         patch.object(_shared, "execute_sell", sell), \
         patch.object(_shared, "_record_signal", new_callable=AsyncMock), MINS_OK, NO_SLEEP:
        res = await _shared._handle_ai_failsafe(_failsafe_ctx(db, cl, bot), pos)
    return res, sell


class TestFailsafePath:
    @pytest.mark.asyncio
    async def test_fully_filled_ladder_no_market_sell_reports_booked_pnl(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, ALL_FILLED)
        res, sell = await _run_failsafe(db_session, cl, bot, pos)
        sell.assert_not_awaited()
        assert res["action"] == "failsafe_sell" and pos.profit_quote > 0
        assert res["profit_quote"] == pytest.approx(pos.profit_quote)
        assert res["trade"] is not None

    @pytest.mark.asyncio
    async def test_partial_fill_sells_remaining_base(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, PARTIAL)
        res, sell = await _run_failsafe(db_session, cl, bot, pos)
        assert res["action"] == "failsafe_sell" and pos.total_base_acquired == pytest.approx(260)
        assert "_base_amount_override" not in sell.await_args.kwargs["signal_data"]

    @pytest.mark.asyncio
    async def test_cancel_failure_sells_only_unreserved_base(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, fail=("s-3",))
        _, sell = await _run_failsafe(db_session, cl, bot, pos)
        assert sell.await_args.kwargs["signal_data"]["_base_amount_override"] == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_all_cancels_fail_holds_without_selling(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, fail=("s-1", "s-2", "s-3"))
        res, sell = await _run_failsafe(db_session, cl, bot, pos)
        sell.assert_not_awaited()
        assert res["action"] == "failsafe_sell_failed"


# ---------------------------------------------------------------- panic sell / panic cancel

async def _run_panic_sell(db, account, bot, pos, cl):
    errors, engine = [], MagicMock()
    engine.return_value.execute_sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
    with patch.object(psr, "get_exchange_client_for_account", AsyncMock(return_value=cl)), \
         patch.object(psr, "_update_task"), \
         patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
         patch("app.trading_engine.trading_engine_v2.StrategyTradingEngine", engine), MINS_OK, NO_SLEEP:
        acted = await psr._close_positions_by_sell(db, "t", account.id, [pos], 1, errors)
    return acted, errors, engine.return_value.execute_sell


class TestPanicSellPath:
    @pytest.mark.asyncio
    async def test_fully_filled_ladder_counts_acted_and_does_not_sell(self, db_session):
        account, bot, pos, cl = await _ladder(db_session, ALL_FILLED)
        acted, errors, sell = await _run_panic_sell(db_session, account, bot, pos, cl)
        sell.assert_not_awaited()
        assert acted == 1 and errors == [] and pos.status == "closed"

    @pytest.mark.asyncio
    async def test_partial_fill_sells_remaining_base(self, db_session):
        account, bot, pos, cl = await _ladder(db_session, PARTIAL)
        acted, errors, sell = await _run_panic_sell(db_session, account, bot, pos, cl)
        assert acted == 1 and sell.await_args.kwargs["signal_data"] is None
        assert pos.total_base_acquired == pytest.approx(260)

    @pytest.mark.asyncio
    async def test_cancel_failure_sells_only_unreserved_base(self, db_session):
        account, bot, pos, cl = await _ladder(db_session, fail=("s-3",))
        acted, _, sell = await _run_panic_sell(db_session, account, bot, pos, cl)
        assert acted == 1 and sell.await_args.kwargs["signal_data"]["_base_amount_override"] == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_all_cancels_fail_is_a_failure_not_a_sale(self, db_session):
        account, bot, pos, cl = await _ladder(db_session, fail=("s-1", "s-2", "s-3"))
        acted, errors, sell = await _run_panic_sell(db_session, account, bot, pos, cl)
        sell.assert_not_awaited()
        assert acted == 0 and "ladder step cancel failed" in errors[0]


async def _run_panic_cancel(db, account, pos, cl):
    errors = []
    with patch.object(psr, "get_exchange_client_for_account", AsyncMock(return_value=cl)), \
         patch.object(psr, "_update_task"), MINS_OK, NO_SLEEP:
        acted = await psr._close_positions_by_cancel(db, "t", account.id, [pos], 1, errors)
    return acted, errors


class TestPanicCancelPath:
    @pytest.mark.asyncio
    async def test_fully_filled_ladder_is_not_overwritten_to_cancelled(self, db_session):
        account, _, pos, cl = await _ladder(db_session, ALL_FILLED)
        acted, errors = await _run_panic_cancel(db_session, account, pos, cl)
        assert pos.status == "closed" and acted == 1 and errors == []

    @pytest.mark.asyncio
    async def test_partial_fill_cancels_remaining_and_marks_cancelled(self, db_session):
        account, _, pos, cl = await _ladder(db_session, PARTIAL)
        await _run_panic_cancel(db_session, account, pos, cl)
        assert pos.status == "cancelled" and not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_cancel_failure_still_marks_cancelled_and_reports(self, db_session):
        account, _, pos, cl = await _ladder(db_session, fail=("s-3",))
        await _run_panic_cancel(db_session, account, pos, cl)
        assert pos.status == "cancelled"  # user asked to cancel the deal; the step stays tracked for the monitor


# ---------------------------------------------------------------- force close

async def _run_force_close(db, bot, pos, cl):
    eng = MagicMock()
    eng.return_value.execute_sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
    with patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
         patch.object(pcs, "StrategyTradingEngine", eng), MINS_OK, NO_SLEEP:
        res = await pcs.close_position_at_market(db, cl, pos, bot, "manual")
    return res, eng.return_value.execute_sell


class TestForceClosePath:
    @pytest.mark.asyncio
    async def test_fully_filled_ladder_returns_last_trade_and_real_pnl(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, ALL_FILLED)
        (trade, pq, pp), sell = await _run_force_close(db_session, bot, pos, cl)
        sell.assert_not_awaited()
        assert trade is not None and pos.status == "closed"
        assert pq == pytest.approx(pos.profit_quote) and pq > 0 and pp == pytest.approx(pos.profit_percentage)

    @pytest.mark.asyncio
    async def test_partial_fill_sells_remaining_base(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, PARTIAL)
        _, sell = await _run_force_close(db_session, bot, pos, cl)
        assert sell.await_args.kwargs["signal_data"] is None and pos.total_base_acquired == pytest.approx(260)

    @pytest.mark.asyncio
    async def test_cancel_failure_sells_only_unreserved_base(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, fail=("s-3",))
        _, sell = await _run_force_close(db_session, bot, pos, cl)
        assert sell.await_args.kwargs["signal_data"]["_base_amount_override"] == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_all_cancels_fail_returns_no_fill_and_does_not_sell(self, db_session):
        _, bot, pos, cl = await _ladder(db_session, fail=("s-1", "s-2", "s-3"))
        res, sell = await _run_force_close(db_session, bot, pos, cl)
        sell.assert_not_awaited()
        assert res == (None, 0.0, 0.0) and pos.status == "open"


# ---------------------------------------------------------------- leftover steps / rollback / sweep

class TestLeftoverSteps:
    @pytest.mark.asyncio
    async def test_sell_that_closes_position_cancels_resting_step(self, db_session):
        _, bot, pos, cl = await _ladder(db_session)
        pos.status = "closed"  # e.g. sub-lot remainder closed it while the steps still rest
        assert await has_active_ladder(db_session, pos.id)
        await ladder_exit.cancel_steps_if_position_closed(db_session, cl, pos)
        assert sorted(cl.cancelled_ok) == ["s-1", "s-2", "s-3"]
        assert not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_force_close_that_closes_position_leaves_no_resting_step(self, db_session):
        _, bot, pos, cl = await _ladder(db_session)
        eng = MagicMock()

        async def sell(**kw):
            kw["position"].status = "closed"
            return MagicMock(), 1.0, 2.0

        eng.return_value.execute_sell = sell
        # the cancel inside prepare_market_exit fails to clear s-3 -> simulate by re-opening it afterwards
        real_prepare = pcs.prepare_market_exit

        async def prepare(db, ex, p):
            res = await real_prepare(db, ex, p)
            row = (await db.execute(select(PendingOrder).where(PendingOrder.order_id == "s-3"))).scalar_one()
            row.status = "pending"
            await db.commit()
            return res

        with patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch.object(pcs, "StrategyTradingEngine", eng), patch.object(pcs, "prepare_market_exit", prepare):
            await pcs.close_position_at_market(db_session, cl, pos, bot, "manual")
        assert pos.status == "closed" and not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_monitor_sweep_cancels_steps_of_closed_positions(self, db_session):
        from app.services.monitors import ladder_order_monitor as mon
        _, _, pos, cl = await _ladder(db_session)
        pos.status = "closed"
        await db_session.commit()
        maker = MagicMock()
        maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
        maker.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch.object(mon, "get_exchange_client_for_account", AsyncMock(return_value=cl)):
            await mon._sweep_orphaned_steps(maker)
        assert sorted(cl.cancelled_ok) == ["s-1", "s-2", "s-3"]
        assert not await has_active_ladder(db_session, pos.id)


class TestBookingRollback:
    @pytest.mark.asyncio
    async def test_failed_booking_rolls_back_half_applied_state_and_row_stays_open(self, db_session):
        _, _, pos, cl = await _ladder(db_session, {"s-1": (100, "FILLED")})
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        with patch("app.trading_engine.ladder_exit._create_sell_trade_record",
                   AsyncMock(side_effect=RuntimeError("db blew up"))):
            ok = await poc._book_ladder_fills(db_session, cl, row, [row])
        assert ok is False
        assert row.status == "pending" and (row.filled_base_amount or 0) == 0 and not row.fills
        assert await _trades(db_session, pos) == []
        with MINS_OK:  # the next attempt books the fill exactly once
            assert await poc._book_ladder_fills(db_session, cl, row, [row]) is True
        assert len(await _trades(db_session, pos)) == 1

    @pytest.mark.asyncio
    async def test_failed_booking_keeps_callers_other_uncommitted_work(self, db_session):
        _, _, pos, cl = await _ladder(db_session, {"s-1": (100, "FILLED")})
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        pos.exit_trigger_reason = "caller-uncommitted-edit"
        await db_session.flush()  # caller work, flushed but not committed
        with patch("app.trading_engine.ladder_exit._create_sell_trade_record",
                   AsyncMock(side_effect=RuntimeError("db blew up"))):
            assert await poc._book_ladder_fills(db_session, cl, row, [row]) is False
        await db_session.refresh(pos)
        assert pos.exit_trigger_reason == "caller-uncommitted-edit"

    @pytest.mark.asyncio
    async def test_failed_booking_after_cancel_never_marks_row_canceled(self, db_session):
        _, _, pos, cl = await _ladder(db_session)
        real = poc._book_ladder_fills
        calls = {"n": 0}

        async def flaky(db, ex, order, siblings=()):
            calls["n"] += 1
            if calls["n"] == 2 and order.order_id == "s-1":  # the post-cancel booking of the first row
                return False
            return await real(db, ex, order, siblings)

        with patch.object(poc, "_book_ladder_fills", flaky), NO_SLEEP:
            res = await poc.cancel_pending_orders_on_exchange(db_session, cl, position_ids=[pos.id])
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        assert res["failed"] == 1 and row.status == "pending"


# ---------------------------------------------------------------- automation sell-all / bull flag

class TestOtherMarketExitCallers:
    @pytest.mark.asyncio
    async def test_automation_sell_all_skips_ladder_closed_and_caps_partial(self, db_session):
        from app.automation import execute_sell_all_positions
        _, bot, pos, cl = await _ladder(db_session, ALL_FILLED)
        rule = types.SimpleNamespace(account_id=pos.account_id, action_config={"bot_id": bot.id})
        eng = MagicMock()
        eng.return_value.execute_sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
        with patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch("app.trading_engine.trading_engine_v2.StrategyTradingEngine", eng), MINS_OK, NO_SLEEP:
            assert await execute_sell_all_positions(rule, db_session, cl) == "Sold 1 positions"
        eng.return_value.execute_sell.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_automation_sell_all_cancel_failure_sells_only_unreserved(self, db_session):
        from app.automation import execute_sell_all_positions
        _, bot, pos, cl = await _ladder(db_session, fail=("s-3",))
        rule = types.SimpleNamespace(account_id=pos.account_id, action_config={"bot_id": bot.id})
        eng = MagicMock()
        eng.return_value.execute_sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
        with patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch("app.trading_engine.trading_engine_v2.StrategyTradingEngine", eng), MINS_OK, NO_SLEEP:
            await execute_sell_all_positions(rule, db_session, cl)
        sd = eng.return_value.execute_sell.await_args.kwargs["signal_data"]
        assert sd["_base_amount_override"] == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_bull_flag_exit_does_not_sell_when_ladder_closed_position(self, db_session):
        from app.monitor.bull_flag_processor import _execute_bull_flag_exit
        _, bot, pos, cl = await _ladder(db_session, ALL_FILLED)
        eng = MagicMock()
        eng.return_value.execute_sell = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
        with patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch("app.trading_engine.trading_engine_v2.StrategyTradingEngine", eng), MINS_OK, NO_SLEEP:
            closed, pq, _ = await _execute_bull_flag_exit(types.SimpleNamespace(exchange=cl), db_session, bot,
                                                          pos, 1.0, "bull flag stop")
        eng.return_value.execute_sell.assert_not_awaited()
        assert closed and pq == pytest.approx(pos.profit_quote)


# ---------------------------------------------------------------- monitor-path atomicity + commit contract


class _ClosingSM:
    """session_maker over the test session; leaving the block closes it, i.e. rolls back uncommitted work."""

    def __init__(self, session):
        self.session = session

    def __call__(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def ctx():
            try:
                yield self.session
            finally:
                await self.session.rollback()
        return ctx()


class TestMonitorBookingAtomicity:
    @pytest.mark.asyncio
    async def test_exception_mid_booking_leaves_no_partial_state(self, db_session):
        from app.services.monitors import ladder_order_monitor as lom
        _, _, pos, cl = await _ladder(db_session, {"s-1": (100, "FILLED")})
        pos_id = pos.id  # ids captured: the closing session expires every instance
        snap = lom.PendingLimitOrderSnapshot(
            position_id=pos_id, account_id=pos.account_id, order_id="s-1", base_amount=100, limit_price=1.01)
        with patch("app.trading_engine.ladder_exit._create_sell_trade_record",
                   AsyncMock(side_effect=RuntimeError("db blew up"))), \
                pytest.raises(RuntimeError):
            await lom._apply_polled_ladder_order(_ClosingSM(db_session), snap, cl, _fill(100, 1.01))
        row = (await db_session.execute(
            select(PendingOrder).where(PendingOrder.order_id == "s-1")
            .execution_options(populate_existing=True))).scalar_one()
        assert row.status == "pending" and (row.filled_base_amount or 0) == 0 and not row.fills
        pos = await db_session.get(Position, pos_id)
        assert await _trades(db_session, pos) == []
        with MINS_OK:  # the next poll books it exactly once
            await lom._apply_polled_ladder_order(_ClosingSM(db_session), snap, cl, _fill(100, 1.01))
        assert len(await _trades(db_session, pos)) == 1


class TestBookingCommitFailureContract:
    @pytest.mark.asyncio
    async def test_commit_failure_discards_whole_transaction_and_row_stays_open(self, db_session):
        """Pins the documented contract: the booking commits, so a failing commit loses the caller's
        uncommitted work too (callers must commit their own edits before cancelling). Nothing raises,
        nothing is half-booked, and the row stays open for the monitor."""
        _, _, pos, cl = await _ladder(db_session, {"s-1": (100, "FILLED")})
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        pos.exit_trigger_reason = "caller-uncommitted-edit"
        real_commit = db_session.commit

        async def failing_commit():
            await db_session.rollback()
            raise RuntimeError("commit failed")

        with MINS_OK, patch.object(db_session, "commit", failing_commit):
            assert await poc._book_ladder_fills(db_session, cl, row, [row]) is False
        await db_session.refresh(pos)
        assert pos.exit_trigger_reason != "caller-uncommitted-edit"
        assert await _trades(db_session, pos) == []
        assert row.status == "pending" and not row.fills
        db_session.commit = real_commit
