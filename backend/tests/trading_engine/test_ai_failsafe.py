"""Tests for AI failsafe sell — must force-market and cancel stuck limits."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.trading_engine.signal_processor._shared import _handle_ai_failsafe
from app.trading_engine.trade_context import TradeContext


def _make_ctx(position=None):
    bot = MagicMock()
    bot.id = 1
    bot.strategy_type = "ai_autonomous"
    bot.name = "AIBot"
    strategy = MagicMock()
    strategy.should_sell_failsafe = AsyncMock(
        return_value=(True, "Profit failsafe triggered"),
    )
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={})
    ctx = MagicMock(spec=TradeContext)
    ctx.db = AsyncMock()
    ctx.exchange = exchange
    ctx.trading_client = MagicMock()
    ctx.bot = bot
    ctx.product_id = "ETH-USD"
    ctx.current_price = 100.0
    ctx.strategy = strategy
    return ctx, bot, strategy, exchange


@pytest.mark.asyncio
async def test_failsafe_cancels_limit_and_force_markets():
    """Failsafe must cancel resting limit-close and call execute_sell with force_market."""
    ctx, bot, strategy, exchange = _make_ctx()
    position = MagicMock()
    position.id = 42
    position.status = "open"
    position.closing_via_limit = True
    position.limit_close_order_id = "lim-stuck"

    trade = MagicMock()
    with patch(
        "app.trading_engine.position_manager.get_active_position",
        new_callable=AsyncMock,
        return_value=position,
    ), patch(
        "app.trading_engine.signal_processor._shared.execute_sell",
        new_callable=AsyncMock,
        return_value=(trade, 1.0, 2.5),
    ) as mock_sell, patch(
        "app.trading_engine.signal_processor._shared._record_signal",
        new_callable=AsyncMock,
    ), patch(
        "app.services.pending_order_cancel.cancel_pending_orders_on_exchange",
        new_callable=AsyncMock,
        return_value={"attempted": 1, "cancelled": 1, "failed": 0},
    ) as mock_cancel_pending, patch(
        "app.trading_engine.ladder_exit.get_reserved_base", new_callable=AsyncMock, return_value=0.0,
    ), patch(
        "app.services.pending_order_cancel.cancel_position_limit_close",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_cancel_limit:
        result = await _handle_ai_failsafe(ctx, position)

    assert result is not None
    assert result["action"] == "failsafe_sell"
    mock_cancel_pending.assert_awaited()
    mock_cancel_limit.assert_awaited()
    assert mock_sell.await_args.kwargs.get("force_market") is True


@pytest.mark.asyncio
async def test_failsafe_returns_failed_when_no_fill():
    ctx, bot, strategy, exchange = _make_ctx()
    position = MagicMock()
    position.id = 7
    position.status = "open"
    position.closing_via_limit = False
    position.limit_close_order_id = None

    with patch(
        "app.trading_engine.position_manager.get_active_position",
        new_callable=AsyncMock,
        return_value=position,
    ), patch(
        "app.trading_engine.signal_processor._shared.execute_sell",
        new_callable=AsyncMock,
        return_value=(None, 0.0, 0.0),
    ), patch(
        "app.services.pending_order_cancel.cancel_pending_orders_on_exchange",
        new_callable=AsyncMock,
        return_value={"attempted": 0, "cancelled": 0, "failed": 0},
    ), patch(
        "app.trading_engine.ladder_exit.get_reserved_base", new_callable=AsyncMock, return_value=0.0,
    ), patch(
        "app.services.pending_order_cancel.cancel_position_limit_close",
        new_callable=AsyncMock,
        return_value=False,
    ):
        result = await _handle_ai_failsafe(ctx, position)

    assert result["action"] == "failsafe_sell_failed"
