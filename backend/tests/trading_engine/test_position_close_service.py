"""close_position_at_market: shared by manual force-close and blacklist liquidation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.trading_engine.position_close_service import close_position_at_market, is_closed_as_dust


@pytest.mark.asyncio
async def test_sets_exit_reason_before_force_market_sell():
    pos = SimpleNamespace(id=1, product_id="ABC-USD", exit_reason=None, status="open", total_base_acquired=5.0)
    bot = SimpleNamespace(strategy_type="macd_dca", strategy_config={})
    exchange = AsyncMock()
    exchange.get_current_price = AsyncMock(return_value=2.0)
    seen = {}

    async def sell(**kw):
        seen["reason"] = kw["position"].exit_reason
        seen.update(kw)
        return MagicMock(), 1.0, 2.0

    engine = MagicMock()
    engine.execute_sell = AsyncMock(side_effect=sell)
    with patch("app.trading_engine.position_close_service.StrategyTradingEngine", return_value=engine), \
            patch("app.strategies.StrategyRegistry.get_strategy", return_value=MagicMock()), \
            patch("app.trading_engine.ladder_exit.get_reserved_base", new=AsyncMock(return_value=0.0)), \
            patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new=AsyncMock()), \
            patch("app.services.pending_order_cancel.cancel_position_limit_close", new=AsyncMock()):
        await close_position_at_market(AsyncMock(), exchange, pos, bot, "blacklisted")
    assert seen["reason"] == "blacklisted"
    assert seen["force_market"] is True
    assert seen["current_price"] == 2.0


def test_is_closed_as_dust():
    assert is_closed_as_dust(None, SimpleNamespace(status="closed"))
    assert not is_closed_as_dust(None, SimpleNamespace(status="open"))
    assert not is_closed_as_dust(object(), SimpleNamespace(status="closed"))
