"""Dust auto-close LOCKED OFF (v3.57.22 protective tests).

v3.57.21 auto-closed five full ~$1 positions at a loss hours after deploy:
with ~$1 base orders on a ~$1-minimum exchange, any dip below the minimum
looked like "dust". It is not — any amount covered by base or DCA buy
orders is a real position, and TP-only configs forbid selling at a loss.
The wrongly closed deals were reopened and ``_is_dust_remnant`` now always
returns False.

These tests pin the lock with strict ``SimpleNamespace`` positions (never
``MagicMock`` — a mock invents any attribute read, which would mask a
broken guard). Every shape below must hold untouched: no close, no order,
no dust Trade row, no position mutation. If a future approved rule
re-enables auto-close, THESE tests are the ones that must change first.
"""

import inspect
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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


def _strict_position(**overrides):
    """Real-attribute position: SimpleNamespace raises on anything unexpected.

    A MagicMock position would invent whatever the code reads, masking a
    broken guard. Every shape below uses this.
    """
    fields = {
        "id": 1711,
        "user_id": 10,
        "account_id": 42,
        "bot_id": 1,
        "product_id": "ALGO-USDC",
        "direction": "long",
        "product_type": "spot",
        "status": "open",
        "total_base_acquired": 7.8,
        "total_quote_spent": 1.0033,
        "total_quote_received": 0.0,
        "average_buy_price": 0.12863,
        "entry_fees_quote": 0.0,
        "exit_fees_quote": 0.0,
        "strategy_config_snapshot": {},
        "closing_via_limit": False,
        "limit_close_order_id": None,
        "exit_reason": None,
        "closed_at": None,
        "sell_price": None,
        "profit_quote": None,
        "profit_percentage": None,
        "profit_usd": None,
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


# Every shape that must NEVER auto-close: full ~$1 deals dipped below the
# minimum (the v3.57.21 misfires), sub-dime crumbs, underwater crumbs.
# (id, position overrides, price)
NEVER_DUST_SHAPES = [
    ("full_dollar_deal_dipped", {}, 0.12809),
    ("profitable_subdime_crumb", {
        "total_base_acquired": 0.1, "total_quote_spent": 0.001,
        "total_quote_received": 2.0, "average_buy_price": 0.01,
    }, 0.011),
    ("underwater_crumb", {
        "total_base_acquired": 0.1, "total_quote_spent": 0.001,
        "total_quote_received": 2.0, "average_buy_price": 0.01,
    }, 0.009),
    ("half_buck_stub", {
        "total_base_acquired": 11.05, "total_quote_spent": 0.495,
        "total_quote_received": 4.0, "average_buy_price": 0.0448,
    }, 0.0448),
]


@pytest.mark.parametrize(
    "shape,overrides,price",
    [pytest.param(s, o, p, id=s) for s, o, p in NEVER_DUST_SHAPES],
)
async def test_dust_autoclose_locked_off(shape, overrides, price):
    """The lock, at decision level: no sell signal on a dust-shaped position
    holds it byte-for-byte untouched — no close, no order, no dust Trade row."""
    db = _make_db()
    ctx = _make_ctx(db, _make_exchange(), MagicMock())
    ctx.strategy.should_sell = AsyncMock(return_value=(False, "holding"))
    position = _strict_position(**overrides)
    before = vars(position).copy()

    result = await _decide_and_execute_sell(
        ctx, position, {"signal_type": "hold", "indicators": {}}, [], None)

    assert result["action"] == "hold"
    assert vars(position) == before
    ctx.trading_client.sell.assert_not_awaited()
    assert [o for o in db.added if isinstance(o, Trade)] == []


def test_dead_auto_dust_plumbing_removed():
    """The disabled auto-dust path (always-False predicate + _dust_sweep flag)
    was one edit from re-enabling the v3.57.21 misfires; it must stay deleted
    until an approved rule replaces it."""
    from app.trading_engine import sell_executor
    from app.trading_engine.signal_processor import sell_decision
    for module in (sell_decision, sell_executor):
        source = inspect.getsource(module)
        assert "_dust_sweep" not in source
        assert "_is_dust_remnant" not in source


async def test_no_signal_never_closes_without_signal():
    """Decision level: no sell signal means hold with the position byte-for-byte
    untouched — no close, no order, no dust Trade row. Covers the full $1
    deal shape from the v3.57.21 misfires."""
    db = _make_db()
    exchange = _make_exchange()
    strategy = MagicMock()
    strategy.should_sell = AsyncMock(return_value=(False, "price below TP target - holding"))
    ctx = _make_ctx(db, exchange, strategy)
    position = _strict_position()
    before = vars(position).copy()
    signal_data = {"signal_type": "hold", "indicators": {}}

    result = await _decide_and_execute_sell(ctx, position, signal_data, [], None)

    assert result["action"] == "hold"
    assert position.status == "open"
    # Untouched: any mutation (status, profit, exit reason, totals) fails here.
    assert vars(position) == before
    ctx.trading_client.sell.assert_not_awaited()
    assert [o for o in db.added if isinstance(o, Trade)] == []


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
