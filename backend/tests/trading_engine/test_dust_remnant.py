"""Dust-remnant auto-close (Deal #1589 SXT-USDC regression).

Two partial Take Profits sold 219.5 of 219.6 SXT, leaving 0.1 SXT (~$0.001,
below the exchange minimum notional). The dust-close path only ran inside
``execute_sell`` on a fresh sell signal — TP already fired and price fell
back below target, so the remnant sat open forever with no re-trigger.

These tests pin the re-trigger: a sub-minimum remnant with NO fresh sell
signal is auto-closed as dust (status closed, profit booked, Trade row
recorded so bought = sold + dust reconciles).
"""

from unittest.mock import AsyncMock, MagicMock, patch

from app.models import Trade
from app.schemas.position import TradeResponse
from app.trading_engine.sell_bookkeeping import _close_sell_position_as_dust
from app.trading_engine.signal_processor.sell_decision import _decide_and_execute_sell
from app.trading_engine.trade_context import TradeContext


def _make_position(**overrides):
    pos = MagicMock()
    pos.id = overrides.get("id", 1589)
    pos.user_id = overrides.get("user_id", 10)
    pos.account_id = overrides.get("account_id", 42)
    pos.product_id = overrides.get("product_id", "SXT-USDC")
    pos.strategy_config_snapshot = overrides.get("strategy_config_snapshot", {})
    pos.total_quote_spent = overrides.get("total_quote_spent", 0.001)
    pos.total_base_acquired = overrides.get("total_base_acquired", 0.1)
    pos.average_buy_price = overrides.get("average_buy_price", 0.01)
    pos.direction = overrides.get("direction", "long")
    pos.product_type = overrides.get("product_type", "spot")
    pos.status = overrides.get("status", "open")
    pos.closing_via_limit = overrides.get("closing_via_limit", False)
    pos.limit_close_order_id = overrides.get("limit_close_order_id", None)
    pos.exit_reason = overrides.get("exit_reason", None)
    pos.exit_fees_quote = overrides.get("exit_fees_quote", 0.0)
    pos.entry_fees_quote = overrides.get("entry_fees_quote", 0.0)
    pos.total_quote_received = overrides.get("total_quote_received", 0.0)
    pos.closed_at = None
    pos.sell_price = None
    pos.profit_quote = None
    pos.profit_percentage = None
    pos.profit_usd = None
    pos.btc_usd_price_at_close = None
    return pos


def _make_db():
    db = AsyncMock()
    added = []
    db.add = MagicMock(side_effect=lambda obj: added.append(obj))
    db.added = added
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    return db


def _make_exchange():
    exchange = AsyncMock()
    exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
    exchange.is_paper_trading = MagicMock(return_value=False)
    # Flush wallet: recorded 0.1 SXT fully available (NOT a clamp shortfall).
    exchange.get_balance = AsyncMock(return_value={"available": "1000000000", "hold": "0"})
    return exchange


def _make_ctx(db, exchange, strategy, price=0.009):
    bot = MagicMock()
    bot.id = 1
    bot.user_id = 10
    bot.last_signal_check = None
    tc = AsyncMock()
    tc.sell = AsyncMock(return_value={
        "success": True,
        "success_response": {"order_id": "should-never-submit"},
        "error_response": {},
    })
    tc.invalidate_balance_cache = AsyncMock()
    return TradeContext(
        db=db, exchange=exchange, trading_client=tc, bot=bot,
        product_id="SXT-USDC", current_price=price, strategy=strategy,
    )


async def test_no_signal_dust_remnant_auto_closes():
    """No fresh sell signal + sub-minimum remnant -> auto dust-close."""
    db = _make_db()
    exchange = _make_exchange()
    strategy = MagicMock()
    strategy.should_sell = AsyncMock(return_value=(False, "price below TP target - holding"))
    ctx = _make_ctx(db, exchange, strategy)
    position = _make_position()
    signal_data = {"signal_type": "hold", "indicators": {}}

    sm = MagicMock()
    sm.is_shutting_down = False
    sm.increment_in_flight = AsyncMock()
    sm.decrement_in_flight = AsyncMock()

    with (
        patch("app.trading_engine.sell_executor.shutdown_manager", sm),
        patch("app.trading_engine.sell_executor.ensure_product_precision", new_callable=AsyncMock),
        patch("app.trading_engine.sell_executor.get_base_precision", return_value=1),
        patch("app.services.order_validation.validate_order_size",
              AsyncMock(return_value=(False, "Order size 0.0009 USDC is below minimum"))),
        patch("app.trading_engine.sell_bookkeeping.broadcast_backend", AsyncMock()),
    ):
        result = await _decide_and_execute_sell(ctx, position, signal_data, [], None)

    assert result["action"] == "sell"
    assert position.status == "closed"
    assert position.sell_price == 0.009
    assert position.profit_quote is not None
    assert position.profit_percentage is not None
    # No exchange order may be submitted for an unsellable remnant.
    ctx.trading_client.sell.assert_not_awaited()
    # Dust close records a Trade row so per-deal history reconciles.
    dust_trades = [
        o for o in db.added
        if isinstance(o, Trade) and getattr(o, "trade_type", None) == "dust"
    ]
    assert len(dust_trades) == 1
    assert dust_trades[0].side == "sell"
    assert dust_trades[0].base_amount == 0.1


async def test_dust_close_records_trade_row():
    """_close_sell_position_as_dust books a sell-side Trade row + profit."""
    db = _make_db()
    exchange = _make_exchange()
    bot = MagicMock()
    bot.id = 1
    position = _make_position(total_base_acquired=0.1, total_quote_spent=0.001)

    with patch("app.trading_engine.sell_bookkeeping.broadcast_backend", AsyncMock()):
        trade, profit, pct = await _close_sell_position_as_dust(
            db, exchange, bot, "SXT-USDC", position, 0.009,
            available_base=0.1,
        )

    assert position.status == "closed"
    assert position.profit_quote is not None
    dust_trades = [
        o for o in db.added
        if isinstance(o, Trade) and getattr(o, "trade_type", None) == "dust"
    ]
    assert len(dust_trades) == 1
    assert dust_trades[0].side == "sell"
    assert dust_trades[0].base_amount == 0.1


def test_dust_trade_history_label():
    """Dust closes read as 'Dust Close' in trade history, not 'Take Profit'."""
    row = TradeResponse(
        id=1, position_id=1589, timestamp="2026-10-01T00:00:00Z", side="sell",
        quote_amount=0.0009, base_amount=0.1, price=0.009, trade_type="dust",
        order_id=None,
    )
    assert row.trade_type_display == "Dust Close"
    regular = TradeResponse(
        id=2, position_id=1589, timestamp="2026-10-01T00:00:00Z", side="sell",
        quote_amount=2.10, base_amount=219.3, price=0.009593, trade_type="sell",
        order_id="abc",
    )
    assert regular.trade_type_display == "Take Profit"
