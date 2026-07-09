"""Tests for sell base-size override (webhook partial sell)."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.trading_engine.sell_executor import _prepare_market_sell_amount


@pytest.mark.asyncio
async def test_prepare_sell_respects_base_override(monkeypatch):
    from app.trading_engine import sell_executor as se

    monkeypatch.setattr(se, "ensure_product_precision", AsyncMock())
    monkeypatch.setattr(se, "get_base_precision", lambda _pid: 8)

    exchange = MagicMock()
    bot = MagicMock()
    position = MagicMock()
    position.total_base_acquired = 1.0

    amount, dust = await _prepare_market_sell_amount(
        db=MagicMock(),
        exchange=exchange,
        bot=bot,
        product_id="ETH-USD",
        position=position,
        current_price=100.0,
        is_paper=True,
        signal_data={"_base_amount_override": 0.25},
    )
    assert dust is None
    assert amount == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_prepare_sell_override_cannot_exceed_held(monkeypatch):
    from app.trading_engine import sell_executor as se

    monkeypatch.setattr(se, "ensure_product_precision", AsyncMock())
    monkeypatch.setattr(se, "get_base_precision", lambda _pid: 8)

    exchange = MagicMock()
    bot = MagicMock()
    position = MagicMock()
    position.total_base_acquired = 0.5

    amount, dust = await _prepare_market_sell_amount(
        db=MagicMock(),
        exchange=exchange,
        bot=bot,
        product_id="ETH-USD",
        position=position,
        current_price=100.0,
        is_paper=True,
        signal_data={"_base_amount_override": 9.0},
    )
    assert dust is None
    assert amount == pytest.approx(0.5)
