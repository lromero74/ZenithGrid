"""Webhook force-sell bypasses strategy.should_sell."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_webhook_force_sell_skips_strategy_should_sell():
    from app.trading_engine.signal_processor.sell_decision import _decide_and_execute_sell

    ctx = MagicMock()
    ctx.db = AsyncMock()
    no_ladder = MagicMock()
    no_ladder.first.return_value = None  # protective path looks for a resting limit ladder
    ctx.db.execute = AsyncMock(return_value=no_ladder)
    ctx.exchange = MagicMock()
    ctx.trading_client = MagicMock()
    ctx.bot = MagicMock()
    ctx.bot.id = 1
    ctx.product_id = "ETH-USD"
    ctx.current_price = 100.0
    strategy = MagicMock()
    strategy.should_sell = AsyncMock(return_value=(False, "no pepe"))
    ctx.strategy = strategy

    position = MagicMock()
    position.id = 9
    position.status = "open"
    position.closing_via_limit = False
    position.strategy_config_snapshot = {}
    position.product_type = "spot"
    position.direction = "long"

    signal = {
        "signal_type": "sell",
        "_webhook_force_sell": True,
        "exit_kind": "webhook",
        "exit_trigger_reason": "TradingView webhook sell",
    }

    with (
        patch(
            "app.trading_engine.signal_processor.sell_decision._resolve_take_profit_mode",
            return_value="market",
        ),
        patch(
            "app.trading_engine.signal_processor.sell_decision._execute_position_close",
            new_callable=AsyncMock,
            return_value=(MagicMock(), 1.0, 2.0),
        ) as mock_close,
        patch(
            "app.trading_engine.signal_processor.sell_decision._record_signal",
            new_callable=AsyncMock,
        ),
        patch(
            "app.trading_engine.signal_processor.sell_decision.save_ai_log",
            new_callable=AsyncMock,
        ),
    ):
        result = await _decide_and_execute_sell(ctx, position, signal, [], None)

    strategy.should_sell.assert_not_awaited()
    mock_close.assert_awaited()
    # force path passes is_protective=True (4th positional)
    assert mock_close.await_args.args[3] is True
    assert result["action"] == "sell"
    assert "webhook" in result["reason"].lower() or "TradingView" in result["reason"]
