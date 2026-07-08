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


# ---- compute_coin_metrics (mocked market data) -----------------------------

@pytest.mark.asyncio
async def test_compute_sets_has_data_from_24h_volume():
    with patch.object(mod.public_market_data, "get_product_stats",
                      AsyncMock(return_value={"volume_24h": 100.0})), \
         patch.object(mod.public_market_data, "get_current_price", AsyncMock(return_value=200.0)), \
         patch.object(mod.public_market_data, "get_candles", AsyncMock(return_value=[])), \
         patch.object(mod.public_market_data, "get_ticker",
                      AsyncMock(return_value={"best_bid": "199", "best_ask": "201"})):
        m = await mod.compute_coin_metrics("FOO-USD")
    assert m.has_data is True
    assert m.volume_24h_usd == pytest.approx(20_000.0)   # 100 base * $200
    assert m.spread_pct == pytest.approx(1.0, abs=0.05)


@pytest.mark.asyncio
async def test_compute_no_stats_leaves_has_data_false():
    """Failure: stats endpoint down → has_data False (no false flag downstream)."""
    with patch.object(mod.public_market_data, "get_product_stats",
                      AsyncMock(side_effect=RuntimeError("api down"))):
        m = await mod.compute_coin_metrics("BAR-USD")
    assert m.has_data is False
    assert is_metric_candidate(m)[0] is False
