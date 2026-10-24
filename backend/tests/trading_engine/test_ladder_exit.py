"""Limit-ladder thin-book exit: pricing/splitting, placement, gates, fills, cancel, steps."""

import types
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from app.models import Account, Bot, PendingOrder, Position, Trade, User
from app.services.monitors.ladder_order_monitor import (
    _apply_polled_ladder_order,
    _snapshot_ladder_orders,
)
from app.services.pending_order_cancel import cancel_pending_orders_on_exchange
from app.trading_engine.ladder_exit import (
    get_ladder_steps,
    has_active_ladder,
    place_ladder_exit,
    plan_ladder_steps,
    prepare_market_exit,
    reconcile_ladder_order,
)
from app.trading_engine.signal_processor import sell_decision
from app.trading_engine.signal_processor.sell_decision import _check_sell_gates
from app.trading_engine.trade_context import TradeContext

T0 = datetime(2026, 1, 1, 12, 0, 0)
MINS = {"base_min_size": "1", "quote_min_size": "1", "base_increment": "1",
        "quote_increment": "0.0001", "quote_currency": "USD", "base_currency": "AVT"}


def _plan(floor=1.0, total=300.0, steps=3, pct=0.5, base_inc=1.0, quote_inc=0.0001,
          min_base=1.0, min_quote=1.0):
    return plan_ladder_steps(floor, total, steps, pct, base_inc, quote_inc, min_base, min_quote)


class TestPlanLadderSteps:
    def test_prices_start_at_floor_and_step_up(self):
        plan = _plan()
        assert [p for p, _ in plan] == pytest.approx([1.0, 1.005, 1.01])

    def test_even_split_last_takes_remainder(self):
        plan = _plan(total=100.0)
        assert [q for _, q in plan] == [33.0, 33.0, 34.0]
        assert sum(q for _, q in plan) == pytest.approx(100.0)

    def test_quantities_floored_to_base_increment(self):
        plan = _plan(total=10.0, base_inc=0.5, steps=3)
        assert all(q % 0.5 == 0 for _, q in plan)
        assert sum(q for _, q in plan) == pytest.approx(10.0)

    def test_crumb_below_increment_is_left_unplaced(self):
        plan = _plan(total=100.7, base_inc=1.0)
        assert sum(q for _, q in plan) == pytest.approx(100.0)

    def test_steps_merge_when_below_min_base(self):
        plan = _plan(total=5.0, min_base=2.0, steps=3)
        assert len(plan) == 2
        assert all(q >= 2.0 for _, q in plan)
        assert sum(q for _, q in plan) == pytest.approx(5.0)

    def test_merges_down_to_single_step(self):
        plan = _plan(total=3.0, min_base=2.0, steps=3)
        assert plan == [(pytest.approx(1.0), pytest.approx(3.0))]

    def test_total_below_min_returns_empty(self):
        assert _plan(total=0.5, min_base=1.0) == []

    def test_min_notional_merges_steps(self):
        # 3 steps of 10 base at $1 = $10 each; min_quote 20 -> 1 step of 30
        plan = _plan(total=30.0, min_quote=20.0)
        assert len(plan) == 1 and plan[0][1] == pytest.approx(30.0)

    def test_price_rounded_up_never_below_floor(self):
        plan = _plan(floor=1.00005, quote_inc=0.001)
        assert all(p >= 1.00005 for p, _ in plan)
        assert plan[0][0] == pytest.approx(1.001)

    def test_nonpositive_floor_returns_empty(self):
        assert _plan(floor=0.0) == []


# ---------------------------------------------------------------- DB fixtures

async def _seed(db, base=300.0):
    user = User(email="ladder@example.com", hashed_password="h", is_active=True, is_superuser=False)
    db.add(user)
    await db.flush()
    account = Account(user_id=user.id, name="A", type="cex", exchange="kraken",
                      is_active=True, is_default=True)
    db.add(account)
    await db.flush()
    bot = Bot(user_id=user.id, account_id=account.id, name="b", strategy_type="indicator_based",
              strategy_config={}, product_ids=["AVT-USD"])
    db.add(bot)
    await db.flush()
    pos = Position(bot_id=bot.id, user_id=user.id, account_id=account.id, product_id="AVT-USD",
                   status="open", opened_at=T0, initial_quote_balance=1000.0,
                   max_quote_allowed=300.0, total_quote_spent=base * 0.9,
                   total_base_acquired=base, average_buy_price=0.9)
    db.add(pos)
    await db.flush()
    return user, account, bot, pos


def _exchange(bids=((1.01, 1000),), place_fail_at=None):
    ex = MagicMock()
    ex.get_product_book = AsyncMock(return_value={"pricebook": {
        "bids": [{"price": str(p), "size": str(s)} for p, s in bids], "asks": []}})
    ex.cancel_order = AsyncMock(return_value=True)
    calls = {"n": 0}

    async def create(**kw):
        calls["n"] += 1
        if place_fail_at is not None and calls["n"] == place_fail_at:
            raise RuntimeError("exchange rejected")
        return {"success_response": {"order_id": f"ord-{calls['n']}"}}

    ex.create_limit_order = AsyncMock(side_effect=create)
    ex.get_btc_usd_price = AsyncMock(return_value=50000.0)
    return ex


CFG = {"take_profit_order_type": "market", "slippage_guard": True, "take_profit_mode": "fixed",
       "max_sell_slippage_pct": 0.5, "thin_book_exit_mode": "limit_ladder",
       "thin_book_ladder_steps": 3, "thin_book_ladder_step_pct": 0.5}


async def _place(db, bot, pos, ex, cfg=CFG):
    with patch("app.trading_engine.ladder_exit.get_product_minimums",
               new_callable=AsyncMock, return_value=MINS):
        return await place_ladder_exit(db, ex, bot, pos, cfg)


class TestPlaceLadderExit:
    @pytest.mark.asyncio
    async def test_places_n_orders_recorded_as_pending_sell_orders(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        placed, msg = await _place(db_session, bot, pos, ex)
        assert placed, msg
        assert ex.create_limit_order.await_count == 3
        rows = (await db_session.execute(select(PendingOrder).order_by(PendingOrder.limit_price))).scalars().all()
        assert [r.trade_type for r in rows] == ["ladder_step_1", "ladder_step_2", "ladder_step_3"]
        assert all(r.side == "SELL" and r.status == "pending" and r.position_id == pos.id for r in rows)
        assert sum(r.base_amount for r in rows) == pytest.approx(300.0)
        # fixed mode: floor = best bid 1.01 * (1 - 0.5%) = 1.00495
        assert rows[0].limit_price >= 1.00495 - 1e-9
        assert rows[1].limit_price > rows[0].limit_price
        assert pos.closing_via_limit is False  # ladder never uses the single-close flag

    @pytest.mark.asyncio
    async def test_never_prices_below_sell_floor(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        for call in ex.create_limit_order.await_args_list:
            assert call.kwargs["limit_price"] >= 1.01 * (1 - 0.005) - 1e-9
            assert call.kwargs["side"] == "SELL"

    @pytest.mark.asyncio
    async def test_idempotent_while_ladder_active(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        assert (await _place(db_session, bot, pos, ex))[0]
        assert await has_active_ladder(db_session, pos.id)
        placed, msg = await _place(db_session, bot, pos, ex)
        assert not placed and "already" in msg.lower()
        assert ex.create_limit_order.await_count == 3

    @pytest.mark.asyncio
    async def test_no_bids_places_nothing(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange(bids=())
        placed, msg = await _place(db_session, bot, pos, ex)
        assert not placed and "paused" in msg.lower()
        ex.create_limit_order.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_book_fetch_failure_places_nothing(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        ex.get_product_book = AsyncMock(side_effect=RuntimeError("boom"))
        placed, _ = await _place(db_session, bot, pos, ex)
        assert not placed
        ex.create_limit_order.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failure_on_later_step_keeps_earlier_steps_tracked(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange(place_fail_at=2)
        placed, _ = await _place(db_session, bot, pos, ex)
        assert placed  # step 1 rests; remainder stays on the position for the next cycle
        rows = (await db_session.execute(select(PendingOrder))).scalars().all()
        assert [r.order_id for r in rows] == ["ord-1"]

    @pytest.mark.asyncio
    async def test_first_step_failure_reports_not_placed(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange(place_fail_at=1)
        placed, _ = await _place(db_session, bot, pos, ex)
        assert not placed
        assert (await db_session.execute(select(PendingOrder))).scalars().all() == []


# ---------------------------------------------------------------- sell gates

def _gpos(**kw):
    d = dict(id=7, total_base_acquired=16385.0, average_buy_price=1.0, total_quote_spent=16385.0,
             entry_fees_quote=0.0, strategy_config_snapshot={}, closing_via_limit=False,
             limit_close_order_id=None, product_type="spot")
    d.update(kw)
    return types.SimpleNamespace(**d)


def _ctx(book):
    ex = MagicMock()
    ex.get_product_book = AsyncMock(return_value={"pricebook": {"bids": book, "asks": []}})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
        )
    )
    return TradeContext(db=db, exchange=ex, trading_client=MagicMock(), bot=MagicMock(),
                        product_id="AVT-USD", current_price=1.0, strategy=MagicMock())


def _b(*levels):
    return [{"price": str(p), "size": str(s)} for p, s in levels]


GCFG = {"take_profit_order_type": "market", "slippage_guard": True,
        "take_profit_mode": "fixed", "max_sell_slippage_pct": 0.5}


async def _gates(ctx, sig, cfg, protective=False, active=False, place=(True, "Ladder placed")):
    with patch.object(sell_decision, "_verify_mark_profit_allows_sell",
                      new_callable=AsyncMock, return_value=(True, "")), \
         patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
         patch.object(sell_decision, "get_ladder_steps", new_callable=AsyncMock, return_value=[]), \
         patch.object(sell_decision, "has_active_ladder", new_callable=AsyncMock, return_value=active), \
         patch.object(sell_decision, "place_ladder_exit", new_callable=AsyncMock,
                      return_value=place) as placer, \
         patch("app.trading_engine.chunked_exit.get_product_minimums",
               new_callable=AsyncMock, return_value=MINS):
        res = await _check_sell_gates(ctx, _gpos(), sig, cfg, protective)
    return res, placer


class TestSellGateLadder:
    @pytest.mark.asyncio
    async def test_depth_blocked_in_ladder_mode_places_ladder_and_holds(self):
        sig = {}
        res, placer = await _gates(_ctx(_b((1.0, 200))), sig, {**GCFG, "thin_book_exit_mode": "limit_ladder"})
        placer.assert_awaited_once()
        assert res["action"] == "hold" and "Ladder placed" in res["reason"]
        assert "_base_amount_override" not in sig

    @pytest.mark.asyncio
    async def test_ladder_placement_failure_falls_back_to_market_chunk(self):
        sig = {}
        res, _ = await _gates(_ctx(_b((1.0, 200))), sig, {**GCFG, "thin_book_exit_mode": "limit_ladder"},
                              place=(False, "Limit ladder paused: x"))
        assert res is None and sig["chunked_exit"] is True and sig["_base_amount_override"] > 0

    @pytest.mark.asyncio
    async def test_already_resting_holds_without_chunk(self):
        sig = {}
        res, _ = await _gates(_ctx(_b((1.0, 200))), sig, {**GCFG, "thin_book_exit_mode": "limit_ladder"},
                              place=(False, "Limit ladder already resting"))
        assert res["action"] == "hold" and "_base_amount_override" not in sig

    @pytest.mark.asyncio
    async def test_paper_exchange_never_ladders_uses_chunk(self):
        sig = {}
        ctx = _ctx(_b((1.0, 200)))
        ctx.exchange.is_paper_trading = MagicMock(return_value=True)
        res, placer = await _gates(ctx, sig, {**GCFG, "thin_book_exit_mode": "limit_ladder"})
        placer.assert_not_awaited()
        assert res is None and sig["chunked_exit"] is True

    @pytest.mark.asyncio
    async def test_default_mode_still_chunks_and_never_places_ladder(self):
        sig = {}
        res, placer = await _gates(_ctx(_b((1.0, 200), (0.999, 97))), sig, GCFG)
        assert res is None and sig["_base_amount_override"] == pytest.approx(297)
        placer.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_explicit_market_chunks_mode_unchanged(self):
        sig = {}
        res, placer = await _gates(_ctx(_b((1.0, 200))), sig, {**GCFG, "thin_book_exit_mode": "market_chunks"})
        assert res is None and "_base_amount_override" in sig
        placer.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_vwap_below_floor_is_not_a_ladder_trigger(self):
        res, placer = await _gates(_ctx(_b((1.0, 1), (0.5, 100000))), {},
                                   {**GCFG, "thin_book_exit_mode": "limit_ladder"})
        assert res["action"] == "hold"
        placer.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_active_ladder_blocks_new_market_attempt(self):
        ctx = _ctx(_b((1.0, 200)))
        res, placer = await _gates(ctx, {}, {**GCFG, "thin_book_exit_mode": "limit_ladder"}, active=True)
        assert res["action"] == "hold" and "ladder" in res["reason"].lower()
        placer.assert_not_awaited()
        ctx.exchange.get_product_book.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cfg_extra", [{"thin_book_exit_mode": "market_chunks"}, {}],
                             ids=["mode_market_chunks", "mode_absent"])
    async def test_active_ladder_blocks_market_attempt_even_after_mode_switched_off(self, cfg_extra):
        ctx = _ctx(_b((1.0, 200)))
        res, placer = await _gates(ctx, {}, {**GCFG, **cfg_extra}, active=True)
        assert res["action"] == "hold" and "Limit ladder resting" in res["reason"]
        placer.assert_not_awaited()
        ctx.exchange.get_product_book.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_protective_exit_ignores_ladder(self):
        ctx = _ctx(_b((1.0, 5)))
        res, placer = await _gates(ctx, {}, {**GCFG, "thin_book_exit_mode": "limit_ladder"},
                                   protective=True, active=True)
        assert res is None
        placer.assert_not_awaited()


class TestProtectiveCancelsLadder:
    @pytest.mark.asyncio
    async def test_protective_sell_cancels_resting_ladder_before_market_exit(self, db_session):
        """Call site: a protective exit cancels ladder steps even with the mode flag off."""
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot = {}
        pos.direction, pos.product_type = "long", "spot"
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        order = []
        ex.cancel_order = AsyncMock(side_effect=lambda oid: order.append(("cancel", oid)) or True)
        ctx = TradeContext(db=db_session, exchange=ex, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())

        async def fake_close(*a, **k):
            order.append(("market_sell", None))
            return MagicMock(), 1.0, 2.0

        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        with patch.object(sell_decision, "_execute_position_close", side_effect=fake_close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch.object(sell_decision, "save_ai_log", new_callable=AsyncMock):
            await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)

        assert [k for k, _ in order].count("cancel") == 3
        assert order[-1] == ("market_sell", None)  # all cancels happen before the market exit
        assert not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_cancel_pending_orders_cancels_all_ladder_rows(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        result = await cancel_pending_orders_on_exchange(
            db_session, ex, position_ids=[pos.id], mark_cancelled=True)
        assert result["cancelled"] == 3 and result["failed"] == 0
        assert ex.cancel_order.await_count == 3
        assert not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_protective_helper_cancels_for_ladder_even_if_mode_flag_flipped_off(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        assert await sell_decision._resting_exit_orders_exist(db_session, pos, {})  # mode off, ladder rests
        await prepare_market_exit(db_session, ex, pos)
        assert ex.cancel_order.await_count == 3
        assert not await sell_decision._resting_exit_orders_exist(db_session, pos, {})

    @pytest.mark.asyncio
    async def test_no_resting_orders_in_default_config(self, db_session):
        _, _, _, pos = await _seed(db_session)
        assert not await sell_decision._resting_exit_orders_exist(db_session, pos, {})


# ---------------------------------------------------------------- fills

async def _filled(db, pos, ex, order_id, size, price, status="FILLED", fee=0.0):
    row = (await db.execute(select(PendingOrder).where(PendingOrder.order_id == order_id))).scalar_one()
    data = {"status": status, "filled_size": str(size), "filled_value": str(size * price),
            "total_fees": str(fee)}
    with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
               new_callable=AsyncMock, return_value=True):
        await reconcile_ladder_order(db, ex, pos, row, data)
    await db.refresh(pos)
    return row


class TestReconcileLadderFills:
    @pytest.mark.asyncio
    async def test_step_fill_books_partial_sell_and_position_stays_open(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        row = await _filled(db_session, pos, ex, "ord-1", 100, 1.005)
        assert row.status == "filled" and row.filled_base_amount == pytest.approx(100)
        trades = (await db_session.execute(select(Trade).where(Trade.position_id == pos.id))).scalars().all()
        assert [t.trade_type for t in trades] == ["partial_sell"]
        assert trades[0].order_id == "ord-1"
        assert pos.status == "open" and pos.total_base_acquired == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_last_step_fill_closes_position(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        await _filled(db_session, pos, ex, "ord-1", 100, 1.005)
        await _filled(db_session, pos, ex, "ord-2", 100, 1.01)
        assert pos.status == "open"
        await _filled(db_session, pos, ex, "ord-3", 100, 1.015)
        assert pos.status == "closed" and pos.profit_quote > 0
        assert not await has_active_ladder(db_session, pos.id)

    @pytest.mark.asyncio
    async def test_partial_fill_increments_booked_once(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        row = await _filled(db_session, pos, ex, "ord-1", 40, 1.005, status="OPEN")
        assert row.status == "partially_filled"
        row = await _filled(db_session, pos, ex, "ord-1", 40, 1.005, status="OPEN")  # replay: no double book
        row = await _filled(db_session, pos, ex, "ord-1", 100, 1.005)
        trades = (await db_session.execute(select(Trade).where(Trade.position_id == pos.id))).scalars().all()
        assert sorted(t.base_amount for t in trades) == pytest.approx([40, 60])
        assert pos.total_base_acquired == pytest.approx(200)
        assert row.status == "filled"

    @pytest.mark.asyncio
    async def test_cancelled_step_marked_canceled_no_trade(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        row = await _filled(db_session, pos, ex, "ord-1", 0, 1.0, status="CANCELLED")
        assert row.status == "canceled"
        assert (await db_session.execute(select(Trade))).scalars().all() == []

    @pytest.mark.asyncio
    async def test_snapshot_only_open_ladder_orders_of_open_positions(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        snaps = await _snapshot_ladder_orders(db_session)
        assert sorted(s.order_id for s in snaps) == ["ord-1", "ord-2", "ord-3"]
        pos.status = "closed"
        await db_session.commit()
        assert await _snapshot_ladder_orders(db_session) == []

    @pytest.mark.asyncio
    async def test_apply_skips_when_order_no_longer_open(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        snap = (await _snapshot_ladder_orders(db_session))[0]
        row = (await db_session.execute(
            select(PendingOrder).where(PendingOrder.order_id == snap.order_id))).scalar_one()
        row.status = "canceled"
        await db_session.commit()
        maker = MagicMock()
        maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
        maker.return_value.__aexit__ = AsyncMock(return_value=False)
        await _apply_polled_ladder_order(maker, snap, ex, {"status": "FILLED", "filled_size": "100",
                                                           "filled_value": "100"})
        assert (await db_session.execute(select(Trade))).scalars().all() == []


# ---------------------------------------------------------------- steps for the API

class TestGetLadderSteps:
    @pytest.mark.asyncio
    async def test_statuses_placed_filled_cancelled_sorted_by_price(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        await _filled(db_session, pos, ex, "ord-1", 100, 1.005)
        await _filled(db_session, pos, ex, "ord-3", 0, 1.0, status="CANCELLED")
        steps = await get_ladder_steps(db_session, pos.id)
        assert [s["status"] for s in steps] == ["filled", "placed", "cancelled"]
        assert steps[0]["price"] < steps[1]["price"] < steps[2]["price"]
        assert steps[0]["base_size"] == pytest.approx(100)

    @pytest.mark.asyncio
    async def test_only_latest_generation_shown(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        await cancel_pending_orders_on_exchange(db_session, ex, position_ids=[pos.id])
        await db_session.commit()
        ex2 = _exchange()
        ex2.create_limit_order = AsyncMock(side_effect=[
            {"success_response": {"order_id": f"gen2-{i}"}} for i in range(3)])
        await _place(db_session, bot, pos, ex2)
        steps = await get_ladder_steps(db_session, pos.id)
        assert len(steps) == 3 and all(s["status"] == "placed" for s in steps)

    @pytest.mark.asyncio
    async def test_empty_without_ladder(self, db_session):
        _, _, _, pos = await _seed(db_session)
        assert await get_ladder_steps(db_session, pos.id) == []

    @pytest.mark.asyncio
    async def test_steps_scoped_to_position(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        assert await get_ladder_steps(db_session, pos.id + 999) == []


class TestClosedPositionLeavesNoRestingSteps:
    @pytest.mark.asyncio
    async def test_close_via_one_step_cancels_the_other_steps_on_exchange(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        ex = _exchange()
        await _place(db_session, bot, pos, ex)
        snap = next(s for s in await _snapshot_ladder_orders(db_session) if s.order_id == "ord-1")
        maker = MagicMock()
        maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
        maker.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True), \
             patch("app.services.monitors.ladder_order_monitor.exchange_is_paper",
                   new_callable=AsyncMock, return_value=False):
            await _apply_polled_ladder_order(
                maker, snap, ex, {"status": "FILLED", "filled_size": "300", "filled_value": "303"})
        await db_session.refresh(pos)
        assert pos.status == "closed"
        assert ex.cancel_order.await_count == 2
        assert not await has_active_ladder(db_session, pos.id)


# ---------------------------------------------------------------- review fixes

class _StrictClient:
    """create_limit_order signature of paper/base/prop-guard clients: NO time_in_force."""

    def __init__(self):
        self.orders, self.cancelled, self.book = [], [], {}

    async def get_product_book(self, product_id, limit=50):
        return {"pricebook": {"bids": [{"price": "1.01", "size": "1000"}], "asks": []}}

    async def create_limit_order(self, product_id, side, limit_price, size=None, funds=None,
                                 post_only=False, client_order_id=None):
        self.orders.append((limit_price, size))
        return {"success_response": {"order_id": f"s-{len(self.orders)}"}}

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        return True

    async def get_order(self, order_id):
        return self.book.get(order_id, {"status": "CANCELLED", "filled_size": "0",
                                        "filled_value": "0", "total_fees": "0"})


class TestStrictClientAndFallback:
    @pytest.mark.asyncio
    async def test_place_ladder_on_signature_strict_client_no_typeerror(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        placed, _ = await _place(db_session, bot, pos, cl)
        assert placed and len(cl.orders) == 3

    @pytest.mark.asyncio
    async def test_first_step_rejection_reports_not_placed_so_gate_chunks(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        placed, msg = await _place(db_session, bot, pos, _exchange(place_fail_at=1))
        assert not placed and "paused" in msg


def _fill(size, price, status="FILLED"):
    return {"status": status, "filled_size": str(size), "filled_value": str(size * price),
            "total_fees": "0"}


async def _cancel_all(db, cl, pos):
    with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
               new_callable=AsyncMock, return_value=True):
        return await cancel_pending_orders_on_exchange(db, cl, position_ids=[pos.id], mark_cancelled=True)


async def _trades(db, pos):
    return (await db.execute(select(Trade).where(Trade.position_id == pos.id)
                             .order_by(Trade.id))).scalars().all()


class TestFillBeforeCancel:
    @pytest.mark.asyncio
    async def test_step_filled_before_cancel_is_booked_and_stays_filled(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        cl.book["s-1"] = _fill(100, 1.01)
        res = await _cancel_all(db_session, cl, pos)
        assert res["failed"] == 0
        assert [t.trade_type for t in await _trades(db_session, pos)] == ["partial_sell"]
        assert pos.total_base_acquired == pytest.approx(200)
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-1"))).scalar_one()
        assert row.status == "filled"
        assert "s-1" not in cl.cancelled

    @pytest.mark.asyncio
    async def test_partial_fill_delta_booked_then_remainder_cancelled(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        cl.book["s-2"] = _fill(40, 1.01, status="OPEN")
        orig = cl.cancel_order

        async def cancel(oid):
            await orig(oid)
            if oid == "s-2":  # more fills land while cancelling, then it goes terminal
                cl.book["s-2"] = _fill(50, 1.01, status="CANCELLED")
            return True

        cl.cancel_order = cancel
        await _cancel_all(db_session, cl, pos)
        trades = await _trades(db_session, pos)
        assert sum(t.base_amount for t in trades) == pytest.approx(50)
        assert pos.total_base_acquired == pytest.approx(250)
        row = (await db_session.execute(select(PendingOrder).where(PendingOrder.order_id == "s-2"))).scalar_one()
        assert row.status == "canceled" and row.filled_base_amount == pytest.approx(50)

    @pytest.mark.asyncio
    async def test_all_steps_filled_closes_position(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        for oid in ("s-1", "s-2", "s-3"):
            cl.book[oid] = _fill(100, 1.01)
        await _cancel_all(db_session, cl, pos)
        assert pos.status == "closed" and cl.cancelled == []

    @pytest.mark.asyncio
    async def test_protective_sell_after_fill_before_cancel_sizes_from_remainder(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot = {}
        pos.direction, pos.product_type = "long", "spot"
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        cl.book["s-1"] = _fill(100, 1.01)
        ctx = TradeContext(db=db_session, exchange=cl, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
        seen = {}

        async def fake_close(c, position, *a, **k):
            seen["base"] = position.total_base_acquired
            return MagicMock(), 1.0, 2.0

        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        with patch.object(sell_decision, "_execute_position_close", side_effect=fake_close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch.object(sell_decision, "save_ai_log", new_callable=AsyncMock), \
             patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True):
            res = await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)
        assert res["action"] == "sell" and seen["base"] == pytest.approx(200)

    @pytest.mark.asyncio
    async def test_protective_sell_skipped_when_fills_closed_position(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot = {}
        pos.direction, pos.product_type = "long", "spot"
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        for oid in ("s-1", "s-2", "s-3"):
            cl.book[oid] = _fill(100, 1.01)
        ctx = TradeContext(db=db_session, exchange=cl, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        close = AsyncMock()
        with patch.object(sell_decision, "_execute_position_close", close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True):
            res = await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)
        close.assert_not_awaited()
        assert res["action"] == "sell" and pos.status == "closed" and res["profit_quote"] == pos.profit_quote

    @pytest.mark.asyncio
    async def test_force_close_path_books_fills_and_skips_sell_when_closed(self, db_session):
        from app.trading_engine import position_close_service as pcs
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        for oid in ("s-1", "s-2", "s-3"):
            cl.book[oid] = _fill(100, 1.01)
        cl.get_current_price = AsyncMock(return_value=1.0)
        with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True), \
             patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()):
            trade, _, _ = await pcs.close_position_at_market(db_session, cl, pos, bot, "manual")
        assert trade is not None and pos.status == "closed"  # the last ladder fill, not a dust close
        assert len(await _trades(db_session, pos)) == 3


class TestProtectiveCancelFailure:
    @pytest.mark.asyncio
    async def test_failed_step_cancel_sells_only_unreserved_base(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot = {}
        pos.direction, pos.product_type = "long", "spot"
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)

        async def cancel(oid):
            if oid == "s-3":
                raise RuntimeError("boom")
            return True

        cl.cancel_order = cancel

        async def still_open(oid):
            return _fill(0, 1.01, status="OPEN") if oid == "s-3" else _fill(0, 1.01, status="CANCELLED")

        cl.get_order = still_open
        ctx = TradeContext(db=db_session, exchange=cl, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        close = AsyncMock(return_value=(MagicMock(), 1.0, 2.0))
        with patch.object(sell_decision, "_execute_position_close", close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch.object(sell_decision, "save_ai_log", new_callable=AsyncMock), \
             patch("app.services.pending_order_cancel.asyncio.sleep", new_callable=AsyncMock):
            await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)
        assert sig["_base_amount_override"] == pytest.approx(200)  # 300 - 100 still resting

    @pytest.mark.asyncio
    async def test_all_cancels_fail_holds_instead_of_selling(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot = {}
        pos.direction, pos.product_type = "long", "spot"
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)

        async def cancel(oid):
            raise RuntimeError("boom")

        cl.cancel_order = cancel
        cl.get_order = AsyncMock(return_value=_fill(0, 1.01, status="OPEN"))
        ctx = TradeContext(db=db_session, exchange=cl, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        close = AsyncMock()
        with patch.object(sell_decision, "_execute_position_close", close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch("app.services.pending_order_cancel.asyncio.sleep", new_callable=AsyncMock):
            res = await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)
        close.assert_not_awaited()
        assert res["action"] == "hold" and "cancel failed" in res["reason"]


class TestHoldReasonNamesFloor:
    @pytest.mark.asyncio
    async def test_resting_ladder_hold_reason_includes_floor_price(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        await _place(db_session, bot, pos, _StrictClient())
        reason = await sell_decision._ladder_hold_reason(db_session, pos.id)
        assert "floor $1.00" in reason
