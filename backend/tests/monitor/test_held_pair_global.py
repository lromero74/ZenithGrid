"""A pair held by ANY bot is fetched at the held tier (shared candle fetches coalesce)."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.coinbase_api import public_market_data as pmd
from app.monitor import multi_bot_monitor as mbm
from app.monitor.multi_bot_monitor import MultiBotMonitor
from app.monitor.pair_processor import _held_scope


def _tier_under(monitor, product_id, positions):
    with _held_scope(monitor, product_id, positions):
        return pmd.public_request_tier.get()


def _monitor(held):
    m = MagicMock()
    m._held_product_ids = set(held)
    return m


def test_pair_held_by_other_bot_runs_at_held_tier():
    assert _tier_under(_monitor({"LDO-USD"}), "LDO-USD", []) == pmd.TIER_HELD


def test_pair_held_by_nobody_stays_ordinary():
    assert _tier_under(_monitor({"BTC-USD"}), "LDO-USD", []) == pmd.TIER_ORDINARY


def test_own_position_still_held_even_if_set_empty():
    assert _tier_under(_monitor(set()), "LDO-USD", [object()]) == pmd.TIER_HELD


def _db(rows=None, exc=None):
    db = MagicMock()
    if exc:
        db.execute = AsyncMock(side_effect=exc)
    else:
        res = MagicMock()
        res.all.return_value = [(r,) for r in rows]
        db.execute = AsyncMock(return_value=res)
    return db


def _factory(db):
    """Session factory yielding ``db`` as an async context manager."""
    class _CM:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *exc):
            return False
    return lambda: _CM()


@pytest.mark.asyncio
async def test_refresh_failure_keeps_previous_set_and_does_not_raise(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mbm.time, "monotonic", lambda: clock[0])
    mon = MultiBotMonitor.__new__(MultiBotMonitor)
    mon._held_product_ids = set()
    mon._held_refreshed_at = None
    await mon._refresh_held_products(_factory(_db(["LDO-USD"])))
    assert mon._held_product_ids == {"LDO-USD"}
    clock[0] += 31
    await mon._refresh_held_products(_factory(_db(exc=RuntimeError("db down"))))
    assert mon._held_product_ids == {"LDO-USD"}


@pytest.mark.asyncio
async def test_refresh_is_rate_limited(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mbm.time, "monotonic", lambda: clock[0])
    mon = MultiBotMonitor.__new__(MultiBotMonitor)
    mon._held_product_ids = set()
    mon._held_refreshed_at = None
    db = _db(["A-USD"])
    await mon._refresh_held_products(_factory(db))
    clock[0] += 5
    await mon._refresh_held_products(_factory(db))
    assert db.execute.await_count == 1
    clock[0] += 30
    await mon._refresh_held_products(_factory(db))
    assert db.execute.await_count == 2
