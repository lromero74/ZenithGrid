"""Direct unit tests for sell_bookkeeping partial-close math.

_create_sell_trade_record splits cost basis and entry fees pro-rata on
partial sells; this pins the fractional fee allocation the integration
tests only reach incidentally.
"""

import types
from unittest.mock import AsyncMock

import pytest

from app.services.pnl_service import calculate_realized_spot_profit
from app.trading_engine.sell_bookkeeping import _accumulate_close_totals, _create_sell_trade_record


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held, sold, precision, expect_closed",
    [
        (0.321, 0.32, 2, True),          # NMR deal #1182: 0.001 left, lot size 0.01 -> unsellable crumb
        (10.1, 10.0, 0, True),           # AIOZ-style whole-unit pair: 0.1 left, lot size 1
        (0.35, 0.34, 2, False),          # exactly one lot left (float 0.0099999...) is still sellable
        (0.35, 0.32, 2, False),          # three lots left
        (2.0, 1.0, 8, False),            # ordinary partial
    ],
)
async def test_remainder_below_lot_size_closes_the_deal(held, sold, precision, expect_closed):
    """A sale that leaves less than the exchange's smallest sellable unit can never be
    completed, so the deal is a full close (the crumb stays in the wallet) instead of an
    open 'dust' deal that sits in Positions forever."""
    from unittest.mock import patch

    pos = _position(total_base_acquired=held, total_quote_spent=held * 10, entry_fees_quote=0.0)
    with patch("app.trading_engine.sell_bookkeeping.get_base_precision", return_value=precision):
        trade, _profit, _pct = await _create_sell_trade_record(
            _db(), _exchange(), pos, "OID-D", "NMR-USD",
            actual_base_sold=sold, quote_received=sold * 12.0,
            actual_price=12.0, fee_quote=0.0, signal_data=None,
        )
    assert (pos.status == "closed") is expect_closed
    assert trade.trade_type == ("sell" if expect_closed else "partial_sell")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "valid, expect_closed",
    [
        (False, True),   # remainder is a whole lot but below the exchange quote/base minimum
        (True, False),   # remainder meets minimums -> genuine partial
    ],
)
async def test_remainder_below_exchange_minimum_closes_the_deal(valid, expect_closed):
    """A remainder >= one lot can still be unsellable (quote_min_size x price / base_min_size)."""
    from unittest.mock import patch

    pos = _position(total_base_acquired=10.0, total_quote_spent=10.0, entry_fees_quote=0.0)
    with patch("app.trading_engine.sell_bookkeeping.get_base_precision", return_value=2), \
            patch("app.services.order_validation.validate_order_size",
                  new=AsyncMock(return_value=(valid, None if valid else "below minimum"))) as vos:
        trade, _p, _pct = await _create_sell_trade_record(
            _db(), _exchange(), pos, "OID-M", "ABC-USD",
            actual_base_sold=9.9, quote_received=9.9, actual_price=1.0, fee_quote=0.0, signal_data=None,
        )
    assert (pos.status == "closed") is expect_closed
    kwargs = vos.await_args.kwargs
    assert kwargs["base_amount"] == pytest.approx(0.1)
    assert kwargs["quote_amount"] == pytest.approx(0.1)


def _no_prior_position(**overrides):
    fields = {
        "total_quote_received": 0.0,
        "profit_quote": 0.0,
        "exit_fees_quote": 0.0,
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def test_no_prior_close_stores_step_percentage():
    """Canonical lifetime close: a no-prior full close stores the step percentage.

    The reconstructed basis (received - exit_fees - profit) cancels
    catastrophically at large magnitudes, so the no-prior plain close keeps
    the step percentage the sell path already computed.
    """
    _profit, step_pct = calculate_realized_spot_profit(200.0, 230.0, 6.0, 1.0)
    pos = _no_prior_position(exit_fees_quote=1.0)
    _accumulate_close_totals(pos, 230.0, 23.0, profit_percentage=step_pct)
    assert pos.total_quote_received == pytest.approx(230.0)
    assert pos.profit_quote == pytest.approx(23.0)
    assert pos.profit_percentage == pytest.approx(step_pct)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spent, received",
    [
        (1.0, 1e22),  # reconstruction stores 0.0; step formula returns 1e24
        (3.0, 1e16),  # reconstruction drifts; step formula is exact
    ],
)
async def test_no_prior_full_close_pins_large_magnitude_vectors(spent, received):
    """End-to-end through the real close path: pinned (1,1e22) and (3,1e16) vectors."""
    fee = 0.01
    step_profit, step_pct = calculate_realized_spot_profit(spent, received, 0.0, fee)
    pos = _position(total_quote_spent=spent, entry_fees_quote=0.0, total_base_acquired=1.0)
    trade, _profit, _pct = await _create_sell_trade_record(
        _db(), _exchange(), pos, "OID-PIN", "ETH-USD",
        actual_base_sold=1.0, quote_received=received,
        actual_price=received, fee_quote=fee, signal_data=None,
    )
    assert trade.trade_type == "sell"
    assert pos.status == "closed"
    assert pos.profit_quote == pytest.approx(step_profit)
    assert pos.profit_percentage == pytest.approx(step_pct)


@pytest.mark.parametrize("bad_pct", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_step_percentage_falls_back_to_reconstruction(bad_pct):
    """Non-finite guard: a bad step percentage never lands on the position."""
    pos = _no_prior_position(exit_fees_quote=1.0)
    _accumulate_close_totals(pos, 230.0, 23.0, profit_percentage=bad_pct)
    # Old reconstruction: basis 230 - 1 - 23 = 206.
    assert pos.profit_percentage == pytest.approx(23.0 / 206.0 * 100.0)


def test_prior_partials_keep_reconstruction():
    """A close with prior steps keeps the lifetime reconstruction, not the step value."""
    _profit, step_pct = calculate_realized_spot_profit(100.0, 115.0, 3.0, 0.5)
    pos = _no_prior_position(total_quote_received=110.0, profit_quote=6.5, exit_fees_quote=1.0)
    _accumulate_close_totals(pos, 115.0, 11.5, profit_percentage=step_pct)
    assert pos.total_quote_received == pytest.approx(225.0)
    assert pos.profit_quote == pytest.approx(18.0)
    assert pos.profit_percentage == pytest.approx(18.0 / 206.0 * 100.0)
