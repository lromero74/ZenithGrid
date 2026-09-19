"""_check_post_only_reprice: post-only close orders chase the ASK (maker), cap
at post_only_max_reprices, and never chase profit below the floor — they never
cross to the taker/bid side."""
import types
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.services.monitors.limit_order_monitor import LimitOrderMonitor
from app.utils.timeutil import utcnow


def _bot(cfg=None):
    return types.SimpleNamespace(strategy_config=cfg or {})


def _mock_db(bot):
    db = AsyncMock()
    result = types.SimpleNamespace(scalars=lambda: types.SimpleNamespace(first=lambda: bot))
    db.execute = AsyncMock(return_value=result)
    db.commit = AsyncMock()
    return db


def _position():
    return types.SimpleNamespace(
        id=1, bot_id=1, product_id="BTC-USD",
        total_base_acquired=1.0, total_quote_spent=100.0,
        strategy_config_snapshot={"take_profit_percentage": 1.0},
    )


def _order(reprice_count=0, age_s=120, limit_price=100.0):
    return types.SimpleNamespace(
        id=9, order_id="ord-1", is_post_only=True, is_manual=False,
        reprice_count=reprice_count, limit_price=limit_price,
        created_at=utcnow() - timedelta(seconds=age_s),
    )


async def test_bot_config_loaded_once_per_monitor_cycle():
    """Failure (pre-fix): every position re-queried the full Bot row (N+1)."""
    bot = _bot({"limit_order_fallback_enabled": False})
    db = _mock_db(bot)
    exch = AsyncMock()
    mon = LimitOrderMonitor(db, exch)
    await mon._check_post_only_reprice(_position(), _order(), {"filled_size": "0"})
    await mon._check_post_only_reprice(_position(), _order(), {"filled_size": "0"})
    assert db.execute.await_count == 1


@pytest.mark.asyncio
async def test_reprices_to_the_ask_and_increments_chase():
    """Happy: stale post-only close repriced to the best ask; count bumped."""
    exch = AsyncMock()
    exch.get_ticker = AsyncMock(return_value={"best_bid": "104", "best_ask": "105"})
    exch.edit_order = AsyncMock(return_value={"success": True})
    order = _order()
    mon = LimitOrderMonitor(_mock_db(_bot()), exch)
    await mon._check_post_only_reprice(_position(), order, {"filled_size": "0"})
    exch.edit_order.assert_awaited_once()
    assert order.reprice_count == 1
    assert order.limit_price == pytest.approx(105.0)  # joined the ask, not the bid


@pytest.mark.asyncio
async def test_stops_at_max_reprices_never_crosses():
    """Edge: at the reprice cap, do NOT touch the order (leave resting, no cross)."""
    exch = AsyncMock()
    exch.get_ticker = AsyncMock(return_value={"best_ask": "105"})
    exch.edit_order = AsyncMock()
    mon = LimitOrderMonitor(_mock_db(_bot({"post_only_max_reprices": 5})), exch)
    await mon._check_post_only_reprice(_position(), _order(reprice_count=5), {"filled_size": "0"})
    exch.edit_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_does_not_chase_profit_below_floor():
    """Failure guard: if the new ask no longer clears the profit floor, don't reprice."""
    exch = AsyncMock()
    # ask 100.5 on cost 100 = 0.5% < 1% floor
    exch.get_ticker = AsyncMock(return_value={"best_ask": "100.5"})
    exch.edit_order = AsyncMock()
    mon = LimitOrderMonitor(_mock_db(_bot()), exch)
    await mon._check_post_only_reprice(_position(), _order(), {"filled_size": "0"})
    exch.edit_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_skips_when_not_yet_timed_out():
    """Edge: a fresh order (within timeout) is left alone."""
    exch = AsyncMock()
    exch.get_ticker = AsyncMock(return_value={"best_ask": "105"})
    exch.edit_order = AsyncMock()
    mon = LimitOrderMonitor(_mock_db(_bot({"post_only_timeout_seconds": 45})), exch)
    await mon._check_post_only_reprice(_position(), _order(age_s=5), {"filled_size": "0"})
    exch.edit_order.assert_not_awaited()
