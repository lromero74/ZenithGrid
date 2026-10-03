"""Collapse-risk signals (lessons from the GWEI and ROBO collapses).

Both coins fell ~85-88% from their ATH after a thin-liquidity / hype rally, with
volume drying up (GWEI) or a young listing dumping its early supply (ROBO). This
module turns those patterns into PURE, data-driven signals computed from daily
candles + 24h volume (free Coinbase public data; no AI). Thresholds and weights
live here as the single source of truth.

Signals (weight): ath_drawdown (2), downtrend (1), volume_price_decline (1),
thin_rally (1), young_listing (1), thin_liquidity (1). A coin is flagged when the
score >= flag_score (3), so no single weak signal can flag a coin. Any signal
whose input is missing is SKIPPED, never guessed.

low_circulating (weight 1) comes from the free CoinGecko supply ratio
(see coingecko_supply.py); skipped when the ratio is unknown. Token-unlock
schedules and order-book depth are not available from free data.

The score is persisted daily (collapse_store.py). A flag (>=3) is a watch-list
entry; a score >= COLLAPSE_BLOCK_SCORE (4) blocks NEW deals only. It never
changes a category or blacklist row.
"""
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from app.indicators.indicator_calculator import IndicatorCalculator

COLLAPSE_THRESHOLDS = {
    "ath_drawdown_pct": -70.0,        # close vs max close in window (<= flags)
    "sma_long_period": 200,           # downtrend: close < SMA(long) and SMA(50) < SMA(long)
    "sma_short_period": 50,
    "trend_window": 30,               # days per half for volume/price comparisons
    "volume_decline_pct": -35.0,      # recent 30d avg vol vs prior 30d avg
    "price_decline_pct": -20.0,       # recent 30d price change (with falling volume)
    "thin_rally_price_pct": 30.0,     # price up >= 30% over 30d ...
    "thin_rally_volume_pct": -30.0,   # ... on volume down >= 30%
    "young_listing_days": 180,        # fewer daily candles than this == young listing
    "min_volume_24h_usd": 250_000.0,  # thin liquidity (looser than the delist 50k screen)
    "min_candles": 30,                # below this, candle-based signals are skipped
    "flag_score": 3,
    "low_circulating_ratio": 0.35,    # circulating / max-or-total supply below this flags
}

# Coins scoring >= this get NO NEW deals from any bot (open deals are untouched).
# Single source of truth: the trader's new-deal gate and the UI both read it.
COLLAPSE_BLOCK_SCORE = 4

SIGNAL_WEIGHTS = {
    "ath_drawdown": 2,
    "downtrend": 1,
    "volume_price_decline": 1,
    "thin_rally": 1,
    "young_listing": 1,
    "thin_liquidity": 1,
    "low_circulating": 1,
}

_SMA = IndicatorCalculator().calculate_sma


@dataclass
class CollapseSignals:
    signals: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    score: int = 0
    flagged: bool = False
    ath_drawdown_pct: Optional[float] = None


def _pct(new: float, old: float) -> Optional[float]:
    return (new - old) / old * 100 if old > 0 else None


def _clean(daily: Sequence[Tuple[Optional[float], Optional[float]]]):
    """Drop rows without a positive close; volume may stay None."""
    out = []
    for close, vol in daily or []:
        try:
            if close is not None and float(close) > 0:
                out.append((float(close), None if vol is None else float(vol)))
        except (TypeError, ValueError):
            continue
    return out


def compute_collapse_signals(
    daily: Sequence[Tuple[Optional[float], Optional[float]]],
    volume_24h_usd: Optional[float],
    supply_ratio: Optional[float] = None,
    thresholds: dict = COLLAPSE_THRESHOLDS,
) -> CollapseSignals:
    """daily = [(close, usd_volume)] oldest -> newest. Pure; never raises on bad data."""
    t = thresholds
    res = CollapseSignals()
    rows = _clean(daily)
    closes = [c for c, _ in rows]

    def add(name: str, reason: str) -> None:
        res.signals.append(name)
        res.reasons.append(reason)
        res.score += SIGNAL_WEIGHTS[name]

    if len(closes) >= t["min_candles"]:
        dd = _pct(closes[-1], max(closes))
        res.ath_drawdown_pct = dd
        if dd is not None and dd <= t["ath_drawdown_pct"]:
            add("ath_drawdown", f"{dd:.0f}% from {len(closes)}d high")
        long_sma = _SMA(closes, t["sma_long_period"])
        short_sma = _SMA(closes, t["sma_short_period"])
        if long_sma and short_sma and closes[-1] < long_sma and short_sma < long_sma:
            add("downtrend", f"below SMA{t['sma_long_period']} with SMA{t['sma_short_period']} under it")
        w = t["trend_window"]
        if len(rows) >= 2 * w:
            vol_new = [v for _, v in rows[-w:]]
            vol_old = [v for _, v in rows[-2 * w:-w]]
            if None not in vol_new and None not in vol_old:
                vchg = _pct(sum(vol_new) / w, sum(vol_old) / w)
                pchg = _pct(closes[-1], closes[-w])
                if vchg is not None and pchg is not None:
                    if vchg <= t["volume_decline_pct"] and pchg <= t["price_decline_pct"]:
                        add("volume_price_decline", f"30d price {pchg:.0f}% on volume {vchg:.0f}%")
                    if pchg >= t["thin_rally_price_pct"] and vchg <= t["thin_rally_volume_pct"]:
                        add("thin_rally", f"30d price +{pchg:.0f}% on volume {vchg:.0f}% (thin rally)")
        if len(closes) < t["young_listing_days"]:
            add("young_listing", f"only {len(closes)}d of history (<{t['young_listing_days']}d)")
    if volume_24h_usd is not None and volume_24h_usd < t["min_volume_24h_usd"]:
        add("thin_liquidity", f"24h volume ${volume_24h_usd:,.0f} < ${t['min_volume_24h_usd']:,.0f}")
    if supply_ratio is not None and 0 < supply_ratio < t["low_circulating_ratio"]:
        add("low_circulating", f"only {supply_ratio:.0%} of supply circulating (unlock overhang)")

    res.flagged = res.score >= t["flag_score"]
    return res
