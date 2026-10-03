"""Direct coverage for the two buy-side money-path guards in buy_decision.py.

`_prevalidate_buy_order` and `_verify_buy_balance_toctou` are the last two
guards between a decided buy and a submitted order. Every other test in the
suite patches them out to reach `_execute_buy_trade`'s ordering logic, which
meant their bodies never executed anywhere: the exchange-minimum pre-validation
and the TOCTOU balance re-check could rot undetected.

These tests call the real functions directly (no patching of the functions
under test) and fake only the outer seams — the exchange client and the
indicator-log write. The exchange fake uses AsyncMock because every method the
real helpers await (`get_product`, `get_balance`) is a coroutine function on
ExchangeClient; a plain MagicMock there would return an un-awaited MagicMock
and either blow up on `await` or silently poison the value under test.

`_prevalidate_buy_order` is exercised against the REAL `validate_order_size`
so the whole minimum-order-size contract (product fetch -> cache -> Decimal
comparison) is covered, not just the branch that consumes it.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.cache import api_cache
from app.trading_engine.signal_processor.buy_decision import (
    _prevalidate_buy_order,
    _verify_buy_balance_toctou,
)
from app.trading_engine.trade_context import TradeContext

PRODUCT_ID = "BTC-USD"
QUOTE = "USD"
# Coinbase's real BTC-USD floor; anything thinner is rejected before an order.
QUOTE_MIN_SIZE = "1.00"

_LOG_TARGET = "app.trading_engine.signal_processor.buy_decision.log_indicator_evaluation"


def _context(exchange, bot_id=41):
    """TradeContext with only the fields the two guards actually read."""
    return TradeContext(
        db=AsyncMock(),
        exchange=exchange,
        trading_client=AsyncMock(),
        bot=MagicMock(id=bot_id, account_id=10, user_id=7),
        product_id=PRODUCT_ID,
        current_price=60_000.0,
        strategy=AsyncMock(),
    )


def _exchange(quote_min_size=QUOTE_MIN_SIZE, balance=None, get_balance_error=None):
    """AsyncMock exchange seam: get_product feeds the real minimum lookup,
    get_balance feeds the real TOCTOU re-check. Both are async on the real
    ExchangeClient, so they must be async here too."""
    exchange = AsyncMock()
    exchange.get_product.return_value = {
        "quote_min_size": quote_min_size,
        "base_min_size": "0.00000001",
        "quote_currency_id": QUOTE,
        "base_currency_id": "BTC",
        "quote_increment": "0.01",
        "base_increment": "0.00000001",
    }
    if get_balance_error is not None:
        exchange.get_balance.side_effect = get_balance_error
    else:
        exchange.get_balance.return_value = {"available": balance}
    return exchange


@pytest.fixture(autouse=True)
async def _clear_minimums_cache():
    """get_product_minimums memoizes into the process-wide SimpleCache for an
    hour. Clear the key so each test sees its own exchange fake rather than a
    minimums dict cached by an earlier test."""
    await api_cache.delete(f"product_minimums_{PRODUCT_ID}")
    yield
    await api_cache.delete(f"product_minimums_{PRODUCT_ID}")


# --------------------------------------------------------------------------
# _prevalidate_buy_order
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prevalidate_returns_none_when_order_size_meets_exchange_minimum():
    exchange = _exchange()
    ctx = _context(exchange)

    with patch(_LOG_TARGET, new_callable=AsyncMock) as log_eval:
        result = await _prevalidate_buy_order(ctx, 25.0, {"signal_type": "buy"})

    # None == "no hold", i.e. the buy proceeds to order placement.
    assert result is None
    exchange.get_product.assert_awaited_once_with(PRODUCT_ID)
    # A valid order must not produce a failure diagnostic.
    log_eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_prevalidate_holds_and_logs_when_quote_amount_below_exchange_minimum():
    """The docstring's motivating case: 15% of a $12 budget split 20 ways is
    $0.09, below Coinbase's $1 floor. Must hold BEFORE the position row is
    created, and the reason must name the exchange minimum."""
    exchange = _exchange()
    ctx = _context(exchange)
    signal_data = {"signal_type": "buy", "indicators": {"rsi": 31.2}}

    with patch(_LOG_TARGET, new_callable=AsyncMock) as log_eval:
        result = await _prevalidate_buy_order(ctx, 0.09, signal_data)

    assert result is not None
    assert result["action"] == "hold"
    assert result["signal"] is signal_data
    assert "below exchange minimum" in result["reason"]
    assert "Order size 0.09 USD is below minimum 1.00 USD for BTC-USD" in result["reason"]

    # The skip must be visible to the user in indicator_logs.
    log_eval.assert_awaited_once()
    kwargs = log_eval.await_args.kwargs
    assert kwargs["db"] is ctx.db
    assert kwargs["bot_id"] == ctx.bot.id
    assert kwargs["product_id"] == PRODUCT_ID
    assert kwargs["phase"] == "order_size_prevalidation"
    assert kwargs["conditions_met"] is False
    assert kwargs["indicators_snapshot"] == {"rsi": 31.2}
    assert kwargs["current_price"] == 60_000.0
    (detail,) = kwargs["conditions_detail"]
    assert detail["type"] == "order_minimum"
    assert detail["indicator"] == "quote_amount"
    assert detail["threshold"] is None
    assert detail["actual_value"] == 0.09
    assert detail["result"] is False
    assert "below minimum 1.00 USD" in detail["reason"]


@pytest.mark.asyncio
async def test_prevalidate_accepts_amount_exactly_at_the_minimum():
    """Boundary is inclusive: the exchange rejects only strictly below."""
    exchange = _exchange()
    ctx = _context(exchange)

    with patch(_LOG_TARGET, new_callable=AsyncMock) as log_eval:
        result = await _prevalidate_buy_order(ctx, 1.00, {"signal_type": "buy"})

    assert result is None
    log_eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_prevalidate_uses_products_real_minimum_not_the_usd_default():
    """A pair with a tighter floor than the USD default must be gated on the
    product's own minimum — this is the guard's whole purpose."""
    exchange = _exchange(quote_min_size="10.00")
    ctx = _context(exchange)

    with patch(_LOG_TARGET, new_callable=AsyncMock):
        result = await _prevalidate_buy_order(ctx, 5.0, {"signal_type": "buy"})

    assert result["action"] == "hold"
    assert "below minimum 10.00 USD" in result["reason"]


# --------------------------------------------------------------------------
# _verify_buy_balance_toctou
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_toctou_passes_when_available_balance_covers_the_quote_amount():
    exchange = _exchange(balance=100.0)
    ctx = _context(exchange)

    result = await _verify_buy_balance_toctou(ctx, 25.0, {"signal_type": "buy"})

    assert result is None
    exchange.get_balance.assert_awaited_once_with(QUOTE)


@pytest.mark.asyncio
async def test_toctou_holds_when_another_pair_task_consumed_the_budget():
    """Concurrent pair tasks race between _calculate_budget() and order
    execution; the loser must hold instead of overdrawing the account."""
    exchange = _exchange(balance=9.50)
    ctx = _context(exchange)
    signal_data = {"signal_type": "buy"}

    result = await _verify_buy_balance_toctou(ctx, 25.0, signal_data)

    assert result["action"] == "hold"
    assert result["signal"] is signal_data
    assert result["reason"] == "Insufficient USD balance at execution time (9.50000000 < 25.00000000)"


@pytest.mark.asyncio
async def test_toctou_passes_when_available_balance_exactly_equals_quote_amount():
    exchange = _exchange(balance=25.0)
    ctx = _context(exchange)

    assert await _verify_buy_balance_toctou(ctx, 25.0, {"signal_type": "buy"}) is None


@pytest.mark.asyncio
async def test_toctou_fails_closed_when_balance_cannot_be_verified():
    """Fail CLOSED: an unverifiable balance must hold, never proceed on a
    stale balance assumption (several tasks doing that over-spend together)."""
    exchange = _exchange(get_balance_error=RuntimeError("exchange 503"))
    ctx = _context(exchange)

    result = await _verify_buy_balance_toctou(ctx, 25.0, {"signal_type": "buy"})

    assert result["action"] == "hold"
    assert "Balance verification failed for USD" in result["reason"]
    assert "exchange 503" in result["reason"]


@pytest.mark.asyncio
async def test_toctou_reads_the_quote_currency_of_the_traded_pair():
    """Guard must check the pair's quote currency, not a hardcoded one."""
    exchange = _exchange(balance=5.0)
    ctx = _context(exchange)
    ctx.product_id = "ETH-BTC"

    result = await _verify_buy_balance_toctou(ctx, 25.0, {"signal_type": "buy"})

    exchange.get_balance.assert_awaited_once_with("BTC")
    assert "Insufficient BTC balance at execution time" in result["reason"]


# --------------------------------------------------------------------------
# Call-through: the guards must actually stop a real _execute_buy_trade
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_call_through_toctou_hold_blocks_order_submission_for_real():
    """Drive _execute_buy_trade with NEITHER guard patched, so the production
    bodies run on the real money path. A racing pair task that already spent
    the budget must stop the order before any position is created."""
    from app.trading_engine.signal_processor.buy_decision import _execute_buy_trade

    exchange = _exchange(quote_min_size="1.00", balance=9.50)
    exchange.get_btc_usd_price.return_value = 60_000.0
    ctx = _context(exchange)
    signal_data = {"signal_type": "buy", "direction": "long"}

    with patch(_LOG_TARGET, new_callable=AsyncMock):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, signal_data, 100.0, "entry matched",
        )

    assert result["action"] == "hold"
    assert "Insufficient USD balance at execution time" in result["reason"]
    # Held before anything downstream could size, create, or submit an order.
    exchange.get_balance.assert_awaited_once_with(QUOTE)


@pytest.mark.asyncio
async def test_call_through_order_size_hold_blocks_order_submission_for_real():
    """Same call-through for the exchange-minimum guard: a $0.09 order on a
    $1-minimum pair must never reach order submission."""
    from app.trading_engine.signal_processor.buy_decision import _execute_buy_trade

    exchange = _exchange(quote_min_size="1.00", balance=100.0)
    exchange.get_btc_usd_price.return_value = 60_000.0
    ctx = _context(exchange)
    signal_data = {"signal_type": "buy", "direction": "long"}

    with patch(_LOG_TARGET, new_callable=AsyncMock) as log_eval:
        result = await _execute_buy_trade(
            ctx, None, 0.09, 100.0, signal_data, 100.0, "entry matched",
        )

    assert result["action"] == "hold"
    assert "below exchange minimum" in result["reason"]
    # Balance was never re-checked: the size guard short-circuited first.
    exchange.get_balance.assert_not_awaited()
    log_eval.assert_awaited_once()
