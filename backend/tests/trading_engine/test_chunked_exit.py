"""Chunked exit: pure chunk math, sell-gate integration, exit-progress read."""

import types
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Trade
from app.trading_engine.chunked_exit import get_exit_progress, max_sellable_chunk
from app.trading_engine.signal_processor.sell_decision import _check_sell_gates
from app.trading_engine.trade_context import TradeContext


def _b(*levels):
    return [{"price": str(p), "size": str(s)} for p, s in levels]


class TestMaxSellableChunk:
    def test_fully_fillable_returns_full_size(self):
        chunk, vwap = max_sellable_chunk(_b((10, 100)), 50, 9.0, 1)
        assert chunk == pytest.approx(50)
        assert vwap == pytest.approx(10)

    def test_partial_depth_returns_largest_chunk_at_floor(self):
        # 10 @ 10, then 8 @ 100. Floor 9.5: slack after level 1 = 10*0.5=5;
        # level 2 costs 1.5 per unit -> 3.333 units more.
        chunk, vwap = max_sellable_chunk(_b((10, 10), (8, 100)), 1000, 9.5, 1)
        assert chunk == pytest.approx(10 + 5 / 1.5)
        assert vwap == pytest.approx(9.5)

    def test_floor_never_violated(self):
        bids = _b((10, 5), (9.8, 5), (9.0, 50), (5.0, 500))
        for floor in (9.99, 9.8, 9.5, 9.0, 7.0):
            chunk, vwap = max_sellable_chunk(bids, 555, floor, 0.0001)
            assert chunk == 0 or vwap >= floor - 1e-9

    def test_best_bid_below_floor_returns_zero(self):
        assert max_sellable_chunk(_b((8, 100)), 10, 9.0, 1) == (0, 0)

    def test_below_min_returns_zero(self):
        assert max_sellable_chunk(_b((10, 0.5)), 100, 9.0, 1) == (0, 0)

    def test_dust_remainder_not_left(self):
        # Book fills 99.5 of 100 at floor; min 1 -> remainder 0.5 < min,
        # so shrink chunk to leave exactly min (99).
        chunk, _ = max_sellable_chunk(_b((10, 99.5)), 100, 9.0, 1)
        assert chunk == pytest.approx(99)

    def test_dust_remainder_full_when_fillable(self):
        chunk, _ = max_sellable_chunk(_b((10, 100)), 100, 9.0, 1)
        assert chunk == pytest.approx(100)


def _pos(**kw):
    d = dict(id=7, total_base_acquired=16385.0, average_buy_price=1.0, total_quote_spent=16385.0,
             entry_fees_quote=0.0, strategy_config_snapshot={}, closing_via_limit=False,
             limit_close_order_id=None, product_type="spot")
    d.update(kw)
    return types.SimpleNamespace(**d)


CFG = {"take_profit_order_type": "market", "slippage_guard": True,
       "take_profit_mode": "fixed", "max_sell_slippage_pct": 0.5}


def _ctx(book=None, fetch_exc=None):
    ex = MagicMock()
    ex.get_product_book = AsyncMock(
        side_effect=fetch_exc, return_value={"pricebook": {"bids": book or [], "asks": []}})
    return TradeContext(db=MagicMock(), exchange=ex, trading_client=MagicMock(), bot=MagicMock(),
                        product_id="AVT-USD", current_price=1.0, strategy=MagicMock())


MINS = {"base_min_size": "1", "quote_min_size": "1", "quote_currency": "USD", "base_currency": "AVT"}


async def _gates(ctx, sig, protective=False, cfg=CFG, pos=None):
    with patch("app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
               new_callable=AsyncMock, return_value=(True, "")), \
         patch("app.trading_engine.signal_processor.sell_decision._record_signal", new_callable=AsyncMock), \
         patch("app.trading_engine.signal_processor.sell_decision.has_active_ladder",
               new_callable=AsyncMock, return_value=False), \
         patch("app.trading_engine.chunked_exit.get_product_minimums",
               new_callable=AsyncMock, return_value=MINS):
        return await _check_sell_gates(ctx, pos or _pos(), sig, cfg, protective)


class TestSellGateChunking:
    @pytest.mark.asyncio
    async def test_depth_blocked_sells_chunk_with_override(self):
        ctx = _ctx(_b((1.0, 200), (0.999, 97)))
        sig = {}
        assert await _gates(ctx, sig) is None
        assert sig["_base_amount_override"] == pytest.approx(297)

    @pytest.mark.asyncio
    async def test_vwap_below_floor_on_full_book_still_holds(self):
        ctx = _ctx(_b((1.0, 1), (0.5, 100000)))
        sig = {}
        res = await _gates(ctx, sig)
        assert res["action"] == "hold" and "_base_amount_override" not in sig

    @pytest.mark.asyncio
    async def test_book_fetch_failure_still_holds(self):
        ctx = _ctx(fetch_exc=RuntimeError("boom"))
        sig = {}
        res = await _gates(ctx, sig)
        assert res["action"] == "hold" and "_base_amount_override" not in sig

    @pytest.mark.asyncio
    async def test_chunk_below_min_holds_paused(self):
        ctx = _ctx(_b((1.0, 0.4)))
        res = await _gates(ctx, {})
        assert res["action"] == "hold" and "Chunked exit paused" in res["reason"]

    @pytest.mark.asyncio
    async def test_protective_unchanged(self):
        ctx = _ctx(_b((1.0, 5)))
        sig = {}
        assert await _gates(ctx, sig, protective=True) is None
        assert "_base_amount_override" not in sig
        ctx.exchange.get_product_book.assert_not_awaited()


class TestGetExitProgress:
    @pytest.mark.asyncio
    async def test_none_without_partials(self, db_session):
        db_session.add(Trade(position_id=1, side="buy", base_amount=10, quote_amount=10, price=1,
                             trade_type="initial", timestamp=datetime(2026, 1, 1)))
        await db_session.commit()
        assert await get_exit_progress(db_session, types.SimpleNamespace(id=1, total_base_acquired=10)) is None

    @pytest.mark.asyncio
    async def test_two_chunks_sum_and_avg(self, db_session):
        t0 = datetime(2026, 1, 1)
        db_session.add_all([
            Trade(position_id=2, side="buy", base_amount=100, quote_amount=100, price=1,
                  trade_type="initial", timestamp=t0),
            Trade(position_id=2, side="sell", base_amount=10, quote_amount=20, price=2,
                  trade_type="partial_sell", timestamp=t0 + timedelta(hours=1)),
            Trade(position_id=2, side="sell", base_amount=30, quote_amount=30, price=1,
                  trade_type="partial_sell", timestamp=t0 + timedelta(hours=2)),
            Trade(position_id=3, side="sell", base_amount=99, quote_amount=99, price=1,
                  trade_type="partial_sell", timestamp=t0 + timedelta(hours=2)),
        ])
        await db_session.commit()
        p = await get_exit_progress(db_session, types.SimpleNamespace(id=2, total_base_acquired=60))
        assert p["sold_base"] == 40 and p["chunks"] == 2
        assert p["avg_price"] == pytest.approx(50 / 40)
        assert p["remaining_base"] == 60
        assert p["started_at"] == t0 + timedelta(hours=1)
        assert p["last_chunk_at"] == t0 + timedelta(hours=2)

    @pytest.mark.asyncio
    async def test_partials_before_last_buy_ignored(self, db_session):
        t0 = datetime(2026, 1, 1)
        db_session.add_all([
            Trade(position_id=4, side="sell", base_amount=5, quote_amount=5, price=1,
                  trade_type="partial_sell", timestamp=t0),
            Trade(position_id=4, side="buy", base_amount=5, quote_amount=5, price=1,
                  trade_type="dca", timestamp=t0 + timedelta(hours=1)),
        ])
        await db_session.commit()
        assert await get_exit_progress(db_session, types.SimpleNamespace(id=4, total_base_acquired=5)) is None
