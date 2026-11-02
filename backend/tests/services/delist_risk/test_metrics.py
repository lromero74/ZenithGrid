"""Tests for the delist-risk metric screen — the pure candidate selector and the
best-effort metric computation."""
from unittest.mock import AsyncMock, patch

import pytest

from app.services.delist_risk import metrics as mod
from app.services.delist_risk.metrics import CoinMetrics, is_metric_candidate


# ---- is_metric_candidate (pure) --------------------------------------------

def test_low_24h_volume_is_a_candidate():
    m = CoinMetrics(product_id="OMNI-USD", volume_24h_usd=10_000, has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("24h volume" in r for r in reasons)


def test_healthy_coin_is_not_flagged():
    m = CoinMetrics(product_id="BTC-USD", volume_24h_usd=5_000_000_000,
                    volume_30d_avg_usd=4_000_000_000, price_change_90d_pct=10,
                    spread_pct=0.01, has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is False
    assert reasons == []


def test_missing_data_never_flags():
    """Failure guard: a coin we couldn't get data for must NOT be flagged."""
    m = CoinMetrics(product_id="NEW-USD", has_data=False)
    assert is_metric_candidate(m) == (False, [])


def test_two_secondary_signals_flag_even_with_ok_volume():
    """Edge: healthy volume but deep price decline AND wide spread → candidate."""
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    price_change_90d_pct=-80, spread_pct=3.0, has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert len(reasons) >= 2


def test_single_secondary_signal_does_not_flag():
    """A lone non-volume signal isn't enough (conservative screen)."""
    m = CoinMetrics(product_id="Y-USD", volume_24h_usd=1_000_000,
                    price_change_90d_pct=-80, has_data=True)
    assert is_metric_candidate(m)[0] is False


# ---- book-status / pair-level / regime-relative signals (pure) ---------------

def test_absent_from_catalog_is_a_candidate():
    """Delisted already: successful catalog fetch, product gone → flag."""
    m = CoinMetrics(product_id="GONE-USD", absent_from_catalog=True, has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("no longer listed" in r for r in reasons)


def test_offline_book_status_is_a_candidate():
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    book_status="offline", has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("offline" in r for r in reasons)


def test_trading_disabled_is_a_candidate():
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    book_status="online", trading_disabled=True, has_data=True)
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("trading disabled" in r for r in reasons)


def test_restricted_modes_are_supporting_signal_only():
    """Limit-only / auction / view-only alone doesn't flag; +1 more does."""
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    restricted_modes=["limit_only"], has_data=True)
    assert is_metric_candidate(m)[0] is False
    m.price_change_90d_pct = -80
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("limit_only" in r for r in reasons)


def test_sole_remaining_book_is_supporting_signal_only():
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    other_online_books=0, has_data=True)
    assert is_metric_candidate(m)[0] is False
    m.price_change_90d_pct = -80
    assert is_metric_candidate(m)[0] is True


def test_bottom_percentile_volume_is_supporting_signal_only():
    m = CoinMetrics(product_id="X-USD", volume_24h_usd=1_000_000,
                    volume_rank_pctile_24h=2.0, has_data=True)
    assert is_metric_candidate(m)[0] is False
    m.price_change_90d_pct = -80
    flagged, reasons = is_metric_candidate(m)
    assert flagged is True
    assert any("percentile" in r for r in reasons)


# ---- fetch_book_context (mocked catalog) ------------------------------------

def _catalog_product(pid, base, quote, status="online", disabled=False,
                     qvol="1000", **modes):
    d = {"product_id": pid, "base_currency_id": base,
         "quote_currency_id": quote, "status": status,
         "trading_disabled": disabled, "cancel_only": False,
         "limit_only": False, "post_only": False, "auction_mode": False,
         "view_only": False, "approximate_quote_24h_volume": qvol}
    d.update(modes)
    return d


@pytest.mark.asyncio
async def test_book_context_builds_status_count_and_percentile():
    catalog = [
        _catalog_product("BTC-USD", "BTC", "USD", qvol="1000000000"),
        _catalog_product("MID-USD", "MID", "USD", qvol="100000"),
        _catalog_product("MID-BTC", "MID", "BTC", qvol="50000"),
        _catalog_product("LOW-USD", "LOW", "USD", qvol="1000", limit_only=True),
        _catalog_product("OLD-USD", "OLD", "USD", status="delisted"),
        _catalog_product("OLD-EUR", "OLD", "EUR", status="online"),
    ]
    with patch.object(mod.public_market_data, "list_products",
                      AsyncMock(return_value=catalog)):
        ctx = await mod.fetch_book_context(["BTC", "MID", "LOW", "OLD", "GONE"])
    assert ctx["BTC"].other_online_books == 0  # USD-only listing is normal
    assert ctx["MID"].other_online_books == 1
    assert ctx["LOW"].restricted_modes == ["limit_only"]
    assert ctx["OLD"].book_status == "delisted"
    assert ctx["GONE"].absent_from_catalog is True
    assert ctx["LOW"].volume_rank_pctile_24h < ctx["MID"].volume_rank_pctile_24h


@pytest.mark.asyncio
async def test_book_context_failure_returns_empty():
    with patch.object(mod.public_market_data, "list_products",
                      AsyncMock(side_effect=RuntimeError("down"))):
        assert await mod.fetch_book_context(["BTC"]) == {}


@pytest.mark.asyncio
async def test_book_context_empty_symbols_skips_fetch():
    with patch.object(mod.public_market_data, "list_products",
                      AsyncMock(return_value=[])) as m:
        assert await mod.fetch_book_context([]) == {}
        m.assert_not_called()


# ---- compute_coin_metrics (mocked market data) -----------------------------

@pytest.mark.asyncio
async def test_compute_sets_has_data_from_24h_volume():
    with patch.object(mod.public_endpoints, "get_product_stats",
                      AsyncMock(return_value={"volume_24h": 100.0})), \
         patch.object(mod.public_endpoints, "get_current_price",
                      AsyncMock(return_value=200.0)) as mock_price, \
         patch.object(mod.public_endpoints, "get_candles", AsyncMock(return_value=[])), \
         patch.object(mod.public_market_data, "get_ticker",
                      AsyncMock(return_value={"best_bid": "199", "best_ask": "201"})):
        m = await mod.compute_coin_metrics("FOO-USD")
        mock_price.assert_awaited_once()  # mock effective, not bypassed
    assert m.has_data is True
    assert m.volume_24h_usd == pytest.approx(20_000.0)   # 100 base * $200
    assert m.spread_pct == pytest.approx(1.0, abs=0.05)


@pytest.mark.asyncio
async def test_compute_no_stats_leaves_has_data_false():
    """Failure: stats endpoint down → has_data False (no false flag downstream)."""
    with patch.object(mod.public_endpoints, "get_product_stats",
                      AsyncMock(side_effect=RuntimeError("api down"))):
        m = await mod.compute_coin_metrics("BAR-USD")
    assert m.has_data is False
    assert is_metric_candidate(m)[0] is False


@pytest.mark.asyncio
async def test_compute_attaches_collapse_signals_without_changing_candidate_screen():
    """Collapse signals are advisory: attached to metrics, never feed is_metric_candidate."""
    day = 86_400
    candles = [{"start": i * day, "close": 10.0 - 9.0 * i / 119 if i < 120 else 1.0,
                "volume": 1_000_000.0} for i in range(150)]
    with patch.object(mod.public_endpoints, "get_product_stats",
                      AsyncMock(return_value={"volume_24h": 1_000_000.0})), \
         patch.object(mod.public_endpoints, "get_current_price",
                      AsyncMock(return_value=1.0)) as mock_price, \
         patch.object(mod.public_endpoints, "get_candles", AsyncMock(return_value=candles)), \
         patch.object(mod.public_market_data, "get_ticker",
                      AsyncMock(return_value={"best_bid": "0.999", "best_ask": "1.001"})):
        m = await mod.compute_coin_metrics("FALL-USD")
        mock_price.assert_awaited_once()  # mock effective, not bypassed
    assert m.collapse is not None and "ath_drawdown" in m.collapse.signals
    import dataclasses
    assert is_metric_candidate(m) == is_metric_candidate(dataclasses.replace(m, collapse=None))
