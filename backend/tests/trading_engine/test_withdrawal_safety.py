"""Withdrawal safety: a withdrawal shrinks every bot's percentage budget.

(A) ceilings + new base orders rescale down; (B) open deals keep their planned
ladder; (D) the rebalancer never sells base held by open positions.
These are characterization tests of already-correct behavior.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import Bot, Position
from app.services.rebalance.rebalance_monitor import RebalanceMonitor
from app.services.rebalance.rebalance_planning import plan_trades
from app.strategies.safety_order_calculator import calculate_base_order_size
from app.trading_engine.signal_processor import _shared as shared
from app.trading_engine.signal_processor._shared import (
    _calculate_budget,
    calculate_soft_ceiling,
)
from app.trading_engine.signal_processor.buy_ceiling_reservation import (
    _bot_ceiling_reservations,
    _ceiling_reservation_ctx,
)
from app.trading_engine.trade_context import TradeContext

CONFIG = {
    "max_concurrent_deals": 5, "max_safety_orders": 3, "safety_order_percentage": 100.0,
    "deal_cooldown_seconds": 0, "enable_soft_ceiling": True,
    "base_order_type": "percentage", "base_order_percentage": 10.0,
}


@pytest.fixture(autouse=True)
def _clean():
    _bot_ceiling_reservations.clear()
    token = _ceiling_reservation_ctx.set(None)
    yield
    _bot_ceiling_reservations.clear()
    _ceiling_reservation_ctx.reset(token)


@pytest.fixture
def _stable(monkeypatch):
    monkeypatch.setattr(shared, "largest_quote_minimum", AsyncMock(return_value=10.0))

    async def _no_decay(db, bot, effective_max, user_max):
        return effective_max

    monkeypatch.setattr(shared, "apply_dynamic_ceiling", _no_decay)


async def _bot(db, account_id=11, user_id=1):
    bot = Bot(user_id=user_id, account_id=account_id, name=f"b{account_id}-{user_id}",
              strategy_type="macd_dca", strategy_config=dict(CONFIG),
              product_ids=["ETH-USD"], budget_percentage=10.0, is_active=True)
    db.add(bot)
    await db.commit()
    await db.refresh(bot)
    return bot


async def _pos(db, bot, *, max_q, spent, product="ETH-USD", status="open", account_id=None):
    p = Position(bot_id=bot.id, account_id=account_id or bot.account_id, user_id=bot.user_id,
                 product_id=product, status=status, direction="long",
                 max_quote_allowed=max_q, total_quote_spent=spent,
                 strategy_config_snapshot=dict(CONFIG))
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


def _ctx(db, bot, exchange=None, strategy=None):
    return TradeContext(
        db=db, exchange=exchange or MagicMock(), trading_client=MagicMock(), bot=bot,
        product_id="ETH-USD", current_price=3000.0,
        strategy=strategy or SimpleNamespace(config=dict(CONFIG)),
    )


# ---- (A) -------------------------------------------------------------------
async def test_a_withdrawal_rescales_soft_ceiling_and_base_order_down(db_session, _stable):
    bot = await _bot(db_session)
    ctx = _ctx(db_session, bot)
    before = await calculate_soft_ceiling(ctx, 2000.0)
    after = await calculate_soft_ceiling(ctx, 1000.0)  # half withdrawn
    assert (before, after) == (5, 2)
    assert calculate_base_order_size(CONFIG, 50.0) == pytest.approx(
        calculate_base_order_size(CONFIG, 100.0) / 2)


# ---- (B) -------------------------------------------------------------------
async def test_b_open_deal_keeps_planned_ladder_after_withdrawal(db_session):
    bot = await _bot(db_session)
    pos = await _pos(db_session, bot, max_q=100.0, spent=40.0)
    for aggregate in (2000.0, 1000.0):
        ex = MagicMock()
        ex.calculate_market_budget = AsyncMock(return_value=aggregate)
        ctx = _ctx(db_session, bot, exchange=ex)
        qb, _ = await _calculate_budget(ctx, pos, "USD", aggregate)
        assert qb == pytest.approx(60.0)  # planned remainder, independent of balance


# ---- (D) -------------------------------------------------------------------
async def test_d_rebalancer_never_sells_base_held_by_open_positions(db_session):
    bot = await _bot(db_session)
    pos = await _pos(db_session, bot, max_q=100.0, spent=100.0)
    pos.total_base_acquired = 1.0  # 1 BTC held by a deal
    pos.product_id = "BTC-USD"
    await db_session.commit()
    mon = RebalanceMonitor()
    account = SimpleNamespace(id=11)
    free = {"USD": 100.0, "BTC": 1.0, "ETH": 0.0, "USDC": 0.0}
    mins = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
    rebal, agg, _ = await mon._build_rebalance_views(db_session, account, free, mins)
    assert rebal["BTC"] == 0.0
    prices = {"BTC-USD": 50000.0, "ETH-USD": 3000.0, "USDC-USD": 1.0}
    targets = {"usd_pct": 100.0, "btc_pct": 0.0, "eth_pct": 0.0, "usdc_pct": 0.0}
    trades = plan_trades(rebal, targets, prices, aggregate=agg)
    assert not [t for t in trades if t["from_currency"] == "BTC"]
