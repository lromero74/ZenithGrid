"""End-to-end wiring: a wound-down book writes NO position and NO history row.

Real SQLite session and the real ``_execute_buy_trade`` path (only the
exchange HTTP call, the product catalog, and the two read-only preflight
checks are stubbed), mirroring test_empty_open_position_regression.py:

1. A limit-only catalog holds the buy before any row is created.
2. A limit-only rejection at submit fails loudly once (real exchange body
   kept), parks the pair, and the NEXT cycle holds with no new rows.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import select

from app.cache import api_cache
from app.models import OrderHistory, Position
from app.trading_engine import restricted_pairs as rp
from app.trading_engine.signal_processor.buy_decision import _execute_buy_trade
from app.trading_engine.trade_context import TradeContext


@pytest.fixture(autouse=True)
async def _clear_minimums_cache():
    """get_product_minimums memoizes per product for an hour: clear XSGD-USDC
    so each test sees its own exchange fake, not a cached dict."""
    await api_cache.delete("product_minimums_XSGD-USDC")
    yield
    await api_cache.delete("product_minimums_XSGD-USDC")


@pytest.fixture(autouse=True)
def _reset_restricted_pair_park():
    # The (venue, product) park is process-global: never leak it between tests.
    # (Account-exchange cache is reset globally by the root conftest.)
    rp._PARKED_UNTIL.clear()
    rp._PARK_REASON.clear()
    yield
    rp._PARKED_UNTIL.clear()
    rp._PARK_REASON.clear()


def _bot():
    return MagicMock(
        id=41,
        user_id=7,
        account_id=10,
        market_type="spot",
        strategy_config={"base_execution_type": "market"},
    )


def _exchange():
    exchange = AsyncMock()
    exchange.get_btc_usd_price.return_value = 1.0
    exchange.is_paper_trading = MagicMock(return_value=True)
    # get_product must return a real dict: production get_product_minimums
    # calls product.get(...) synchronously. A bare AsyncMock returns an
    # AsyncMock product whose .get() creates un-awaited coroutines that leak
    # into later tests under -W error (see T-test-isolation-unraisable).
    exchange.get_product.return_value = {
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency_id": "USDC",
        "base_currency_id": "XSGD",
        "quote_increment": "0.01",
        "base_increment": "0.00000001",
    }
    return exchange


def _limit_only_400():
    request = httpx.Request(
        "POST", "https://api.exchange.coinbase.com/api/v3/brokerage/orders"
    )
    response = httpx.Response(
        400,
        request=request,
        text='{"error": "INVALID_ARGUMENT", "message": "Orderbook is in limit only mode"}',
    )
    return httpx.HTTPStatusError("400 Bad Request", request=request, response=response)


def _ctx(db, bot, exchange, trading_client):
    return TradeContext(
        db=db,
        exchange=exchange,
        trading_client=trading_client,
        bot=bot,
        product_id="XSGD-USDC",
        current_price=1.0,
        strategy=AsyncMock(),
        entry_authorization=None,
    )


def _limit_only_catalog():
    return [{"product_id": "XSGD-USDC", "status": "online", "limit_only": True}]


def _clean_catalog():
    return [{"product_id": "XSGD-USDC", "status": "online"}]


def _preflight_patches():
    return (
        patch(
            "app.trading_engine.signal_processor.buy_decision._prevalidate_buy_order",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._verify_buy_balance_toctou",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.trading_engine.buy_executor.validate_order_size",
            new_callable=AsyncMock,
            return_value=(True, ""),
        ),
    )


async def _row_counts(db_session):
    positions = (
        (await db_session.execute(select(Position).where(Position.bot_id == 41)))
        .scalars()
        .all()
    )
    history = (
        (await db_session.execute(select(OrderHistory).where(OrderHistory.bot_id == 41)))
        .scalars()
        .all()
    )
    return positions, history


@pytest.mark.asyncio
async def test_limit_only_catalog_writes_no_rows(db_session):
    """A limit-only book holds the buy: no position row, no history row."""
    trading_client = AsyncMock()
    ctx = _ctx(db_session, _bot(), _exchange(), trading_client)
    patches = _preflight_patches() + (
        patch(
            "app.trading_engine.restricted_pairs.list_products",
            new_callable=AsyncMock,
            return_value=_limit_only_catalog(),
        ),
    )
    for p in patches:
        p.start()
    try:
        result = await _execute_buy_trade(
            ctx, None, 1.0, 100.0, {"direction": "long"}, None, "test signal",
        )
    finally:
        for p in patches:
            p.stop()

    assert result["action"] == "hold"
    assert "limit_only" in result["reason"]
    positions, history = await _row_counts(db_session)
    assert positions == []
    assert history == []
    trading_client.buy.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejection_parks_and_next_cycle_holds(db_session):
    """First rejection fails loudly once (body kept); the next cycle holds."""
    trading_client = AsyncMock()
    trading_client.buy.side_effect = _limit_only_400()
    ctx = _ctx(db_session, _bot(), _exchange(), trading_client)
    patches = _preflight_patches() + (
        patch(
            "app.trading_engine.restricted_pairs.list_products",
            new_callable=AsyncMock,
            return_value=_clean_catalog(),
        ),
    )
    for p in patches:
        p.start()
    try:
        first = await _execute_buy_trade(
            ctx, None, 1.0, 100.0, {"direction": "long"}, None, "test signal",
        )
        positions, history = await _row_counts(db_session)
        second = await _execute_buy_trade(
            ctx, None, 1.0, 100.0, {"direction": "long"}, None, "test signal",
        )
        positions_after, history_after = await _row_counts(db_session)
    finally:
        for p in patches:
            p.stop()

    # First attempt: one failed position + one failed history row WITH body.
    assert first["action"] == "none"
    assert len(positions) == 1
    assert positions[0].status == "failed"
    assert len(history) == 1
    assert "limit only mode" in (history[0].error_message or "")
    # Second cycle: parked hold, no new rows, no second submit.
    assert second["action"] == "hold"
    assert "parked" in second["reason"]
    assert len(positions_after) == 1
    assert len(history_after) == 1
    assert trading_client.buy.await_count == 1


@pytest.mark.asyncio
async def test_dca_hold_writes_no_rows_and_no_error_text(db_session):
    """A DCA on a limit-only book holds: no order, no history row, position untouched."""
    position = Position(
        bot_id=41,
        account_id=10,
        user_id=7,
        product_id="XSGD-USDC",
        status="open",
        initial_quote_balance=100.0,
        max_quote_allowed=25.0,
        strategy_config_snapshot={"dca_execution_type": "market"},
    )
    db_session.add(position)
    await db_session.flush()

    bot = _bot()
    bot.strategy_config = {"dca_execution_type": "market"}
    trading_client = AsyncMock()
    ctx = _ctx(db_session, bot, _exchange(), trading_client)
    patches = _preflight_patches() + (
        patch(
            "app.trading_engine.restricted_pairs.list_products",
            new_callable=AsyncMock,
            return_value=_limit_only_catalog(),
        ),
    )
    for p in patches:
        p.start()
    try:
        result = await _execute_buy_trade(
            ctx, position, 1.0, 100.0, {"direction": "long"}, None, "dca reason",
        )
    finally:
        for p in patches:
            p.stop()

    assert result["action"] == "hold"
    assert "limit_only" in result["reason"]
    db_session.expire_all()
    positions, history = await _row_counts(db_session)
    assert len(positions) == 1
    assert positions[0].status == "open"
    assert positions[0].last_error_message is None
    assert history == []
    trading_client.buy.assert_not_awaited()
