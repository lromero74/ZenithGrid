"""Coinbase-liquidity metrics for the delist-risk screen.

Coinbase delists mostly for thin/declining Coinbase volume + poor liquidity — a
different axis than the fundamentals categories. This module computes those
measurable signals and a PURE screen (`is_metric_candidate`) that selects
candidates for the (costly) AI fundamentals pass. Thresholds live here as the
single source of truth.
"""
import logging
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from app.coinbase_api import public_market_data

logger = logging.getLogger(__name__)

# Single source of truth — tunable. Calibrate against the live coin universe
# (dry-run) before enabling in prod.
DELIST_RISK_THRESHOLDS = {
    "min_volume_24h_usd": 50_000.0,      # below → primary candidate signal
    "min_volume_30d_avg_usd": 75_000.0,  # sustained thin volume
    "volume_decline_pct_90d": -60.0,     # volume collapse over ~90d
    "price_decline_pct_90d": -70.0,      # deep, sustained price decline
    "max_spread_pct": 1.5,               # wide spread ⇒ poor liquidity
}

_SECONDS_PER_DAY = 86_400


@dataclass
class CoinMetrics:
    product_id: str
    volume_24h_usd: Optional[float] = None
    volume_30d_avg_usd: Optional[float] = None
    volume_change_90d_pct: Optional[float] = None
    price_change_90d_pct: Optional[float] = None
    spread_pct: Optional[float] = None
    # False when we couldn't get the primary signal — NEVER flag on missing data.
    has_data: bool = False


def is_metric_candidate(
    m: CoinMetrics, thresholds: dict = DELIST_RISK_THRESHOLDS
) -> Tuple[bool, List[str]]:
    """PURE screen. Returns (is_candidate, human reasons).

    Conservative by design (the AI pass is the confirmatory step): flags when the
    PRIMARY low-volume signal trips, or when ≥2 signals trip together. Never flags
    a coin we lack data for.
    """
    if not m.has_data:
        return False, []

    reasons: List[str] = []
    t = thresholds
    low_volume = False

    if m.volume_24h_usd is not None and m.volume_24h_usd < t["min_volume_24h_usd"]:
        reasons.append(f"24h volume ${m.volume_24h_usd:,.0f} < ${t['min_volume_24h_usd']:,.0f}")
        low_volume = True
    if m.volume_30d_avg_usd is not None and m.volume_30d_avg_usd < t["min_volume_30d_avg_usd"]:
        reasons.append(f"30d avg volume ${m.volume_30d_avg_usd:,.0f} < ${t['min_volume_30d_avg_usd']:,.0f}")
        low_volume = True
    if m.volume_change_90d_pct is not None and m.volume_change_90d_pct <= t["volume_decline_pct_90d"]:
        reasons.append(f"90d volume {m.volume_change_90d_pct:.0f}% (collapsing)")
    if m.price_change_90d_pct is not None and m.price_change_90d_pct <= t["price_decline_pct_90d"]:
        reasons.append(f"90d price {m.price_change_90d_pct:.0f}%")
    if m.spread_pct is not None and m.spread_pct > t["max_spread_pct"]:
        reasons.append(f"spread {m.spread_pct:.2f}% > {t['max_spread_pct']}% (thin book)")

    flagged = low_volume or len(reasons) >= 2
    return flagged, reasons


async def compute_coin_metrics(product_id: str) -> CoinMetrics:
    """Best-effort metrics for a product. Primary (volume_24h_usd) drives
    has_data; secondaries (candle-derived, spread) are None on failure so a
    data hiccup never produces a false flag."""
    m = CoinMetrics(product_id=product_id)
    try:
        stats = await public_market_data.get_product_stats(product_id)
        price = await public_market_data.get_current_price(product_id)
        vol_base_24h = float(stats.get("volume_24h") or 0)
        if price and vol_base_24h > 0:
            m.volume_24h_usd = vol_base_24h * float(price)
            m.has_data = True
    except Exception as e:
        logger.debug(f"delist metrics: 24h stats unavailable for {product_id}: {e}")
        return m  # no primary signal → has_data stays False

    # Secondary: ~90d of daily candles for trailing volume + price/volume trend.
    try:
        now = int(time.time())
        candles = await public_market_data.get_candles(
            product_id, now - 90 * _SECONDS_PER_DAY, now, granularity="ONE_DAY"
        )
        # candle: {start, low, high, open, close, volume}. Order oldest→newest.
        ordered = sorted(
            (c for c in candles if c.get("close") and c.get("volume") is not None),
            key=lambda c: int(c["start"]),
        )
        daily_usd = [float(c["volume"]) * float(c["close"]) for c in ordered]
        closes = [float(c["close"]) for c in ordered]
        if len(daily_usd) >= 30:
            m.volume_30d_avg_usd = sum(daily_usd[-30:]) / 30
            avg_first = sum(daily_usd[:30]) / 30
            avg_last = sum(daily_usd[-30:]) / 30
            if avg_first > 0:
                m.volume_change_90d_pct = (avg_last - avg_first) / avg_first * 100
        if len(closes) >= 2 and closes[0] > 0:
            m.price_change_90d_pct = (closes[-1] - closes[0]) / closes[0] * 100
    except Exception as e:
        logger.debug(f"delist metrics: candle history unavailable for {product_id}: {e}")

    # Secondary: spread from the ticker.
    try:
        ticker = await public_market_data.get_ticker(product_id)
        bid = float(ticker.get("best_bid") or ticker.get("bid") or 0)
        ask = float(ticker.get("best_ask") or ticker.get("ask") or 0)
        if bid > 0 and ask > 0:
            mid = (bid + ask) / 2
            m.spread_pct = (ask - bid) / mid * 100
    except Exception as e:
        logger.debug(f"delist metrics: ticker spread unavailable for {product_id}: {e}")

    return m
