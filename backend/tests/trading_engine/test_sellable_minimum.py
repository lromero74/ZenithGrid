"""Sellable-minimum buy floor: a buy must leave a position that can be SOLD.

Incident (bot 42, AERO-USDC): a 1.023 USDC base order cleared the $1 buy
minimum, the fee came out of the quote, base floored to the 0.1 increment,
leaving a $0.936 position -- below the $1 sell minimum, so take-profit could
never sell the dust.

These tests call the real floor helpers directly (no patching of the functions
under test) and fake only the outer seam -- the exchange client's get_product
-- plus the process-wide minimums cache between tests.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.cache import api_cache
from app.product_precision import floor_to_precision
from app.trading_engine.signal_processor.post_admission_checks import (
    _enforce_sellable_floor,
    min_sellable_quote,
)
from app.trading_engine.trade_context import TradeContext

PRODUCT_ID = "AERO-USDC"
PRICE = 0.78031
# Real taker fee observed on the incident fill; the floor assumes a slightly
# higher fee so tier/rounding drift never makes it too low.
FEE = 0.009


def _sellable_value(quote, price, fee):
    """Post-fee, post-floor position value, mirroring the executor's flooring."""
    base = floor_to_precision(quote * (1 - fee) / price, 1)  # base_increment 0.1
    return base * price


def _context(exchange, market_type="spot"):
    bot = MagicMock(id=42, account_id=10, user_id=7)
    bot.market_type = market_type
    return TradeContext(
        db=AsyncMock(),
        exchange=exchange,
        trading_client=AsyncMock(),
        bot=bot,
        product_id=PRODUCT_ID,
        current_price=PRICE,
        strategy=AsyncMock(),
    )


def _exchange():
    exchange = AsyncMock()
    exchange.get_product.return_value = {
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency_id": "USDC",
        "base_currency_id": "AERO",
        "quote_increment": "0.01",
        "base_increment": "0.1",
    }
    return exchange


@pytest.fixture(autouse=True)
async def _clear_minimums_cache():
    await api_cache.delete(f"product_minimums_{PRODUCT_ID}")
    yield
    await api_cache.delete(f"product_minimums_{PRODUCT_ID}")


# --------------------------------------------------------------------------
# min_sellable_quote (pure floor math)
# --------------------------------------------------------------------------


class TestMinSellableQuote:
    def test_incident_amount_was_not_sellable(self):
        assert _sellable_value(1.023, PRICE, FEE) < 1.0

    def test_aero_floor_survives_fee_floor_and_buffer(self):
        from app.trading_engine.signal_processor.post_admission_checks import (
            SELLABLE_SAFETY_BUFFER,
        )

        q = min_sellable_quote(1.0, 0.00000001, 0.1, 0.01, PRICE, FEE)
        assert q > 1.023
        value = _sellable_value(q, PRICE, FEE)
        assert value * (1 - SELLABLE_SAFETY_BUFFER) >= 1.0

    @pytest.mark.parametrize(
        "quote_min,base_min,inc,price,dec",
        [
            (1.0, 1e-8, 0.01, 50000.0, 2),  # USD pair, coarse increment vs price
            (1.0, 1e-8, 1e-8, 2.5, 8),  # USDC, fine increment
            (0.0001, 1e-8, 1.0, 0.00000321, 0),  # BTC quote, whole-unit base
            (1.0, 5.0, 1.0, 0.5, 0),  # base_min dominates
        ],
    )
    def test_floor_always_sellable(self, quote_min, base_min, inc, price, dec):
        from app.trading_engine.signal_processor.post_admission_checks import (
            SELLABLE_SAFETY_BUFFER,
        )

        q = min_sellable_quote(quote_min, base_min, inc, 1e-8, price, FEE)
        value = floor_to_precision(q * (1 - FEE) / price, dec) * price
        needed = max(quote_min, base_min * price)
        assert value * (1 - SELLABLE_SAFETY_BUFFER) >= needed * (1 - 1e-9)

    def test_bad_inputs_return_zero(self):
        assert min_sellable_quote(1.0, 0.1, 0.1, 0.01, 0.0, FEE) == 0.0
        assert min_sellable_quote(1.0, 0.1, 0.1, 0.01, PRICE, 1.0) == 0.0


# --------------------------------------------------------------------------
# _enforce_sellable_floor (buy-path guard)
# --------------------------------------------------------------------------


async def test_bumps_incident_order_within_budget():
    from app.trading_engine.signal_processor.post_admission_checks import (
        SELLABLE_SAFETY_BUFFER,
    )

    ctx = _context(_exchange())
    amount, hold = await _enforce_sellable_floor(
        ctx, 1.023, 50.0, {"signal_type": "buy", "direction": "long"},
    )
    assert hold is None
    assert amount > 1.023
    value = _sellable_value(amount, PRICE, FEE)
    assert value * (1 - SELLABLE_SAFETY_BUFFER) >= 1.0


async def test_holds_when_floor_exceeds_budget():
    ctx = _context(_exchange())
    amount, hold = await _enforce_sellable_floor(
        ctx, 1.023, 1.10, {"signal_type": "buy", "direction": "long"},
    )
    assert hold is not None
    assert hold["action"] == "hold"
    assert "sellable minimum" in hold["reason"].lower()
    assert amount == 1.023


async def test_passes_through_when_already_above_floor():
    ctx = _context(_exchange())
    amount, hold = await _enforce_sellable_floor(
        ctx, 25.0, 100.0, {"signal_type": "buy", "direction": "long"},
    )
    assert (amount, hold) == (25.0, None)


# --------------------------------------------------------------------------
# Call-through: the floor must actually stop a real _execute_buy_trade
# --------------------------------------------------------------------------


async def test_call_through_sellable_hold_blocks_order_submission_for_real():
    """Drive _execute_buy_trade with NO guard patched. The $1.023 incident
    order passes the $1 buy minimum, so pre-validation lets it through; the
    sellable floor (~$1.27) exceeds the $1.10 budget and must hold BEFORE the
    balance re-check or anything downstream (no position, no order)."""
    from unittest.mock import patch

    from app.trading_engine.signal_processor.buy_decision import _execute_buy_trade

    exchange = _exchange()
    exchange.get_btc_usd_price.return_value = 60_000.0
    exchange.get_balance.return_value = {"available": 1.10}
    ctx = _context(exchange)
    signal_data = {"signal_type": "buy", "direction": "long"}

    with patch(
        "app.trading_engine.signal_processor.buy_decision.log_indicator_evaluation",
        new_callable=AsyncMock,
    ):
        result = await _execute_buy_trade(
            ctx, None, 1.023, 1.10, signal_data, 1.10, "entry matched",
        )

    assert result["action"] == "hold"
    assert "sellable minimum" in result["reason"].lower()
    # Held before the balance re-check could run, let alone order submission.
    exchange.get_balance.assert_not_awaited()


async def test_skips_shorts_and_perps():
    ctx = _context(_exchange())
    amount, hold = await _enforce_sellable_floor(
        ctx, 1.023, 50.0, {"signal_type": "buy", "direction": "short"},
    )
    assert (amount, hold) == (1.023, None)
    perp_ctx = _context(_exchange(), market_type="perps")
    amount, hold = await _enforce_sellable_floor(
        perp_ctx, 1.023, 50.0, {"signal_type": "buy", "direction": "long"},
    )
    assert (amount, hold) == (1.023, None)
