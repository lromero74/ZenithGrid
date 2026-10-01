"""Direct unit tests for sell_bookkeeping partial-close math.

_create_sell_trade_record splits cost basis and entry fees pro-rata on
partial sells; this pins the fractional fee allocation the integration
tests only reach incidentally.
"""

import types
from unittest.mock import AsyncMock

import pytest

from app.trading_engine.sell_bookkeeping import _create_sell_trade_record


def _position(**overrides):
    fields = {
        "id": 7,
        "total_base_acquired": 2.0,
        "total_quote_spent": 200.0,
        "entry_fees_quote": 6.0,
        "exit_fees_quote": 0.0,
        "total_quote_received": 0.0,
        "average_buy_price": 100.0,
        "exit_reason": None,
        "status": "open",
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def _db():
    db = AsyncMock()
    db.add = lambda obj: None  # sync
    return db


def _exchange(btc_usd=60000.0):
    exchange = AsyncMock()
    exchange.get_btc_usd_price = AsyncMock(return_value=btc_usd)
    return exchange


@pytest.mark.asyncio
async def test_partial_sell_scales_fees_and_inventory_pro_rata():
    """Partial fill: half the inventory takes half the cost and fees."""
    pos = _position()
    trade, profit_quote, profit_pct = await _create_sell_trade_record(
        _db(), _exchange(), pos, "OID-1", "ETH-USD",
        actual_base_sold=1.0, quote_received=110.0,
        actual_price=110.0, fee_quote=0.5, signal_data=None,
    )
    # (110 - 0.5) - (100 + 3.0) = 6.5 on a 103.0 allocated cost basis.
    assert profit_quote == pytest.approx(6.5)
    assert profit_pct == pytest.approx(6.5 / 103.0 * 100.0)
    assert trade.trade_type == "partial_sell"
    assert trade.quote_amount == pytest.approx(110.0)
    # Remaining inventory halves; per-unit cost basis unchanged.
    assert pos.total_base_acquired == pytest.approx(1.0)
    assert pos.total_quote_spent == pytest.approx(100.0)
    assert pos.entry_fees_quote == pytest.approx(3.0)
    assert pos.status == "open"


@pytest.mark.asyncio
async def test_full_sell_closes_and_books_profit():
    """Full fill: position closes with fee-net profit recorded."""
    pos = _position()
    trade, profit_quote, profit_pct = await _create_sell_trade_record(
        _db(), _exchange(), pos, "OID-2", "ETH-USD",
        actual_base_sold=2.0, quote_received=230.0,
        actual_price=115.0, fee_quote=1.0, signal_data=None,
    )
    # (230 - 1.0) - (200 + 6.0) = 23.0 on a 206.0 cost basis.
    assert profit_quote == pytest.approx(23.0)
    assert profit_pct == pytest.approx(23.0 / 206.0 * 100.0)
    assert trade.trade_type == "sell"
    assert pos.status == "closed"
    assert pos.profit_quote == pytest.approx(23.0)


@pytest.mark.asyncio
async def test_partial_then_full_close_accumulates_deal_profit():
    """Deal #1589 regression: partial TP profits must survive the final close.

    Buys cost 200 + 6 fees. Partial sells half for 110 (fee 0.5) -> +6.5;
    final sells the rest for 115 (fee 0.5) -> +11.5. The closed deal must
    book the lifetime +18.0 on the full 206.0 cost basis — not just the
    last step — and keep every dollar received.
    """
    pos = _position()
    await _create_sell_trade_record(
        _db(), _exchange(), pos, "OID-1", "ETH-USD",
        actual_base_sold=1.0, quote_received=110.0,
        actual_price=110.0, fee_quote=0.5, signal_data=None,
    )
    assert pos.status == "open"
    assert pos.profit_quote == pytest.approx(6.5)
    assert pos.profit_usd == pytest.approx(6.5)
    trade, profit_quote, profit_pct = await _create_sell_trade_record(
        _db(), _exchange(), pos, "OID-2", "ETH-USD",
        actual_base_sold=1.0, quote_received=115.0,
        actual_price=115.0, fee_quote=0.5, signal_data=None,
    )
    assert trade.trade_type == "sell"
    assert pos.status == "closed"
    # Lifetime: received 225, exit fees 1.0, profit 18.0 on 206.0 cost.
    assert pos.total_quote_received == pytest.approx(225.0)
    assert pos.profit_quote == pytest.approx(18.0)
    assert pos.profit_usd == pytest.approx(18.0)
    assert pos.profit_percentage == pytest.approx(18.0 / 206.0 * 100.0)
