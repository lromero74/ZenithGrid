"""Smoke tests for the limit-ladder fixes: real client signature/class and the real cancel paths."""

import inspect
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from app.exchange_clients.base import ExchangeClient
from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.models import PendingOrder, Trade
from app.trading_engine import position_close_service as pcs
from app.trading_engine.signal_processor import sell_decision
from app.trading_engine.trade_context import TradeContext
from tests.trading_engine.test_ladder_exit import (
    CFG, GCFG, MINS, _fill, _gpos, _place, _seed, _StrictClient, _trades,
)

BIDS = [{"price": "1.0", "size": "200"}]


class _RealSignatureClient(_StrictClient):
    """Every exchange client's true create_limit_order signature gates the call."""

    async def create_limit_order(self, *args, **kwargs):
        for cls in (PaperTradingClient, ExchangeClient):
            inspect.signature(cls.create_limit_order).bind(self, *args, **kwargs)  # TypeError if mismatched
        return await super().create_limit_order(*args, **kwargs)


def _paper_client():
    """The real PaperTradingClient; only the price-data network layer (real_client) is faked."""
    account = types.SimpleNamespace(id=1, is_paper_trading=True, paper_balances=None)
    real = MagicMock()
    real.get_product_book = AsyncMock(return_value={"pricebook": {"bids": BIDS, "asks": []}})
    return PaperTradingClient(account, real_client=real)


async def _gate(exchange, cfg):
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
        )
    )
    ctx = TradeContext(db=db, exchange=exchange, trading_client=MagicMock(), bot=MagicMock(),
                       product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
    sig = {}
    with patch.object(sell_decision, "_verify_mark_profit_allows_sell",
                      new_callable=AsyncMock, return_value=(True, "")), \
         patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
         patch.object(sell_decision, "has_active_ladder", new_callable=AsyncMock, return_value=False), \
         patch("app.trading_engine.chunked_exit.get_product_minimums",
               new_callable=AsyncMock, return_value=MINS):
        res = await sell_decision._check_sell_gates(ctx, _gpos(), sig, cfg, False)
    return res, sig


class TestSmokeRealClientSignature:
    @pytest.mark.asyncio
    async def test_paper_client_in_ladder_mode_uses_chunk_path_no_typeerror(self):
        client = _paper_client()
        assert client.is_paper_trading() is True
        res, sig = await _gate(client, {**GCFG, "thin_book_exit_mode": "limit_ladder"})
        assert res is None and sig["chunked_exit"] is True and sig["_base_amount_override"] > 0

    @pytest.mark.asyncio
    async def test_ladder_placement_with_real_signature_does_not_raise(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _RealSignatureClient()
        placed, msg = await _place(db_session, bot, pos, cl, CFG)
        assert placed, msg
        assert len(cl.orders) == 3


class TestSmokeFillBeforeCancelRealPaths:
    @pytest.mark.asyncio
    async def test_protective_path_books_filled_step_and_sizes_market_sell_to_remainder(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        pos.strategy_config_snapshot, pos.direction, pos.product_type = {}, "long", "spot"
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        cl.book["s-1"] = _fill(100, 1.01)
        ctx = TradeContext(db=db_session, exchange=cl, trading_client=MagicMock(), bot=bot,
                           product_id="AVT-USD", current_price=1.0, strategy=MagicMock())
        seen = {}

        async def close(c, position, sig, is_sl):
            seen["base"] = position.total_base_acquired
            return MagicMock(), 1.0, 1.0

        sig = {"signal_type": "sell", "_webhook_force_sell": True, "exit_kind": "webhook",
               "exit_trigger_reason": "stop"}
        with patch.object(sell_decision, "_execute_position_close", side_effect=close), \
             patch.object(sell_decision, "_record_signal", new_callable=AsyncMock), \
             patch.object(sell_decision, "save_ai_log", new_callable=AsyncMock), \
             patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True):
            await sell_decision._decide_and_execute_sell(ctx, pos, sig, [], None)
        trades = await _trades(db_session, pos)
        assert [t.trade_type for t in trades] == ["partial_sell"] and trades[0].order_id == "s-1"
        assert seen["base"] == pytest.approx(200)
        rows = (await db_session.execute(select(PendingOrder))).scalars().all()
        assert not [r for r in rows if r.status in ("pending", "partially_filled")]

    @pytest.mark.asyncio
    async def test_force_close_with_every_step_filled_books_all_and_sells_nothing(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        for oid in ("s-1", "s-2", "s-3"):
            cl.book[oid] = _fill(100, 1.01)
        cl.get_current_price = AsyncMock(return_value=1.0)
        with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True), \
             patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch("app.trading_engine.position_close_service.StrategyTradingEngine") as eng:
            trade, _, _ = await pcs.close_position_at_market(db_session, cl, pos, bot, "manual")
        eng.assert_not_called()
        assert trade is not None and pos.status == "closed"  # last ladder fill, real P&L
        assert len(await _trades(db_session, pos)) == 3 and isinstance(Trade, type)

    @pytest.mark.asyncio
    async def test_force_close_partial_fill_sells_remainder_only(self, db_session):
        _, _, bot, pos = await _seed(db_session)
        cl = _StrictClient()
        await _place(db_session, bot, pos, cl)
        cl.book["s-1"] = _fill(100, 1.01)
        cl.get_current_price = AsyncMock(return_value=1.0)
        seen = {}

        class Eng:
            def __init__(self, **kw):
                pass

            async def execute_sell(self, position, **kw):
                seen["base"] = position.total_base_acquired
                return MagicMock(), 0.0, 0.0

        with patch("app.trading_engine.sell_bookkeeping._remainder_meets_minimums",
                   new_callable=AsyncMock, return_value=True), \
             patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
             patch("app.trading_engine.position_close_service.StrategyTradingEngine", Eng):
            await pcs.close_position_at_market(db_session, cl, pos, bot, "manual")
        assert seen["base"] == pytest.approx(200)
