"""Collapse-risk signals learned from the GWEI / ROBO collapses (synthetic fixtures)."""
from app.services.delist_risk.collapse_signals import (
    COLLAPSE_THRESHOLDS, compute_collapse_signals,
)


def _series(prices, vols):
    return list(zip(prices, vols))


def _linear(a, b, n):
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def gwei_like():
    # 300d: speculative spike to 10, then structural bleed to 1.2; volume dries up
    prices = _linear(1.0, 10.0, 120) + _linear(10.0, 1.2, 180)
    vols = [2_000_000.0] * 270 + [1_000_000.0] * 30
    return _series(prices, vols)


def robo_like():
    # young listing (120d): pump, then airdrop-dump -85%
    prices = _linear(1.0, 6.0, 30) + _linear(6.0, 0.9, 90)
    vols = [3_000_000.0] * 120
    return _series(prices, vols)


def healthy_large_cap():
    prices = _linear(100.0, 140.0, 300)
    vols = [900_000_000.0] * 300
    return _series(prices, vols)


def test_gwei_like_is_flagged():
    s = compute_collapse_signals(gwei_like(), volume_24h_usd=900_000)
    assert s.flagged is True
    assert "ath_drawdown" in s.signals and "downtrend" in s.signals
    assert "volume_price_decline" in s.signals


def test_robo_like_is_flagged_with_young_listing():
    s = compute_collapse_signals(robo_like(), volume_24h_usd=3_000_000)
    assert s.flagged is True
    assert "ath_drawdown" in s.signals and "young_listing" in s.signals


def test_healthy_large_cap_not_flagged():
    s = compute_collapse_signals(healthy_large_cap(), volume_24h_usd=900_000_000)
    assert s.flagged is False and s.signals == []


def test_thin_rally_signal():
    prices = [1.0] * 240 + _linear(1.0, 2.0, 60)
    vols = [5_000_000.0] * 270 + [2_000_000.0] * 30
    s = compute_collapse_signals(_series(prices, vols), volume_24h_usd=2_000_000)
    assert "thin_rally" in s.signals


def test_missing_or_short_data_skips_without_crash():
    assert compute_collapse_signals([], None).flagged is False
    s = compute_collapse_signals(_series([1.0, 0.0, None], [1.0, 1.0, None]), None)
    assert s.flagged is False


def test_missing_volume_skips_volume_signals_only():
    s = compute_collapse_signals([(p, None) for p, _ in gwei_like()], volume_24h_usd=None)
    assert "volume_price_decline" not in s.signals
    assert "ath_drawdown" in s.signals


def test_single_weak_signal_not_enough():
    assert COLLAPSE_THRESHOLDS["flag_score"] >= 3
    s = compute_collapse_signals(_series(_linear(1, 0.9, 60), [1e6] * 60), volume_24h_usd=1e6)
    assert s.flagged is False
