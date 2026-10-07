"""CoinGecko supply-ratio fetch: mapping safety, rate limiting, caching (never hits the network)."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.delist_risk import coingecko_supply as cg
from app.services.delist_risk.collapse_signals import compute_collapse_signals
from tests.services.delist_risk.test_collapse_signals import robo_like


@pytest.fixture(autouse=True)
def _fresh():
    cg.reset_supply_cache()
    yield
    cg.reset_supply_cache()


def _e(sym, circ, total=None, mx=None, price=1.0):
    return {"symbol": sym, "circulating_supply": circ, "total_supply": total, "max_supply": mx,
            "current_price": price}


def _resp(status=200, data=None, headers=None):
    r = MagicMock(status_code=status, headers=headers or {})
    r.json.return_value = data
    r.raise_for_status = MagicMock()
    return r


def test_ratio_prefers_max_then_total():
    t = cg.build_supply_table([_e("aaa", 2, total=10), _e("bbb", 2, total=10, mx=100)])
    assert t["AAA"].ratio == pytest.approx(0.2) and t["BBB"].ratio == pytest.approx(0.02)


def test_ambiguous_symbol_is_skipped_never_guessed():
    t = cg.build_supply_table([_e("dup", 1, total=10), _e("dup", 5, total=10), _e("ok", 1, total=2)])
    assert "DUP" not in t and "OK" in t


def test_missing_or_nonsense_supply_skipped():
    t = cg.build_supply_table([_e("a", None, total=10), _e("b", 5, None), _e("c", 50, total=10), _e("d", 0, 10)])
    assert t == {}


def test_price_mismatch_drops_ratio():
    info = cg.SupplyInfo(0.2, 100.0)
    assert cg.usable_ratio(info, 1.0) is None
    assert cg.usable_ratio(info, 95.0) == 0.2
    assert cg.usable_ratio(info, None) == 0.2 and cg.usable_ratio(None, 1.0) is None


@pytest.mark.asyncio
async def test_fetch_pages_and_caches():
    client = MagicMock()
    client.get = AsyncMock(return_value=_resp(data=[_e("robo", 2, total=10)]))
    sleep = AsyncMock()
    t1 = await cg.fetch_supply_table(client, sleep)
    t2 = await cg.fetch_supply_table(client, sleep)
    assert t1["ROBO"].ratio == pytest.approx(0.2) and t2 is t1
    assert client.get.await_count == 1  # short page ends paging; second call is cached


@pytest.mark.asyncio
async def test_rate_limit_backs_off_with_retry_after_then_succeeds():
    client = MagicMock()
    client.get = AsyncMock(side_effect=[_resp(429, headers={"Retry-After": "7"}),
                                        _resp(data=[_e("robo", 2, total=10)])])
    sleep = AsyncMock()
    t = await cg.fetch_supply_table(client, sleep)
    sleep.assert_awaited_with(7.0)
    assert "ROBO" in t


@pytest.mark.asyncio
async def test_persistent_rate_limit_gives_empty_and_is_not_cached():
    client = MagicMock()
    client.get = AsyncMock(return_value=_resp(429))
    t = await cg.fetch_supply_table(client, AsyncMock())
    assert t == {} and client.get.await_count == cg.MAX_RETRIES
    client.get = AsyncMock(return_value=_resp(data=[_e("robo", 2, total=10)]))
    assert "ROBO" in await cg.fetch_supply_table(client, AsyncMock())


@pytest.mark.asyncio
async def test_network_error_returns_empty():
    client = MagicMock()
    client.get = AsyncMock(side_effect=RuntimeError("boom"))
    assert await cg.fetch_supply_table(client, AsyncMock()) == {}


def test_robo_like_now_also_gets_low_circulating():
    base = compute_collapse_signals(robo_like(), 3_000_000)
    s = compute_collapse_signals(robo_like(), 3_000_000, supply_ratio=0.2)
    assert "low_circulating" in s.signals and s.score == base.score + 1


def test_low_circulating_boundary_and_missing():
    assert "low_circulating" not in compute_collapse_signals(robo_like(), 3e6, supply_ratio=0.35).signals
    assert "low_circulating" not in compute_collapse_signals(robo_like(), 3e6, supply_ratio=None).signals
    assert "low_circulating" in compute_collapse_signals(robo_like(), 3e6, supply_ratio=0.349).signals
