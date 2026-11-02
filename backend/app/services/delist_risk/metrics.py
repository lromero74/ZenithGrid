"""Coinbase-liquidity metrics for the delist-risk screen.

Coinbase delists mostly for thin/declining Coinbase volume + poor liquidity — a
different axis than the fundamentals categories. This module computes those
measurable signals and a PURE screen (`is_metric_candidate`) that selects
candidates for the (costly) AI fundamentals pass. Thresholds live here as the
single source of truth.
"""
import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from app.coinbase_api import public_endpoints
from app.coinbase_api import public_market_data
from app.coinbase_api.public_request_health import CALLER_DELIST_RISK, with_caller
from app.services.delist_risk.coingecko_supply import SupplyInfo, usable_ratio
from app.services.delist_risk.collapse_signals import CollapseSignals, compute_collapse_signals

logger = logging.getLogger(__name__)

# Single source of truth — tunable. Calibrate against the live coin universe
# (dry-run) before enabling in prod.
DELIST_RISK_THRESHOLDS = {
    "min_volume_24h_usd": 50_000.0,      # below → primary candidate signal
    "min_volume_30d_avg_usd": 75_000.0,  # sustained thin volume
    "volume_decline_pct_90d": -60.0,     # volume collapse over ~90d
    "price_decline_pct_90d": -70.0,      # deep, sustained price decline
    "max_spread_pct": 1.5,               # wide spread ⇒ poor liquidity
    "min_volume_rank_pctile_24h": 5.0,   # bottom 5% of USD-book volume (regime-relative)
}

# Product flags that mean "this book is being wound down" short of delisting.
# Single source of truth for "market orders will be rejected" book flags —
# shared by the delist-risk classifier and the pre-trade restricted-pair
# guard (app.trading_engine.restricted_pairs). Extend here, not at call sites.
RESTRICTED_BOOK_FLAGS = ("cancel_only", "limit_only", "post_only", "auction_mode", "view_only")

_SECONDS_PER_DAY = 86_400
# One daily-candle fetch (Coinbase max 350) feeds both the 90d metrics and the collapse signals.
_CANDLE_HISTORY_DAYS = 300
_DELIST_WINDOW_DAYS = 90


@dataclass
class BookContext:
    """Per-asset snapshot from the (cached) product catalog: book status,
    pair-level breadth, and regime-relative volume rank. Built ONCE per
    classifier run via fetch_book_context — never per coin."""
    symbol: str
    # Set when the catalog fetch succeeded but {SYM}-USD is gone (delisted).
    absent_from_catalog: bool = False
    book_status: Optional[str] = None
    trading_disabled: Optional[bool] = None
    restricted_modes: List[str] = field(default_factory=list)
    # Other ONLINE books for the same base asset (pair-level breadth).
    other_online_books: Optional[int] = None
    # 0–100: % of USD books with 24h quote volume <= this book's.
    volume_rank_pctile_24h: Optional[float] = None


@dataclass
class CoinMetrics:
    product_id: str
    volume_24h_usd: Optional[float] = None
    volume_30d_avg_usd: Optional[float] = None
    volume_change_90d_pct: Optional[float] = None
    price_change_90d_pct: Optional[float] = None
    spread_pct: Optional[float] = None
    # Book/catalog signals (copied from BookContext by compute_coin_metrics).
    absent_from_catalog: bool = False
    book_status: Optional[str] = None
    trading_disabled: Optional[bool] = None
    restricted_modes: List[str] = field(default_factory=list)
    other_online_books: Optional[int] = None
    volume_rank_pctile_24h: Optional[float] = None
    # Advisory collapse-risk signals (warn-only; never feeds is_metric_candidate).
    collapse: Optional[CollapseSignals] = None
    # False when we couldn't get the primary signal — NEVER flag on missing data.
    # (Exception: absent_from_catalog, which IS data — the catalog answered.)
    has_data: bool = False


async def fetch_book_context(symbols: List[str]) -> Dict[str, BookContext]:
    """Build per-symbol catalog context from ONE cached list_products() call.

    Fail-safe: any fetch/parse problem → {} (callers treat missing context
    as 'no book signal', never as a flag).
    """
    out: Dict[str, BookContext] = {}
    wanted = {s.upper() for s in symbols}
    if not wanted:
        return out
    try:
        products = await public_market_data.list_products()
    except Exception as e:
        logger.debug(f"delist metrics: product catalog unavailable: {e}")
        return out

    try:
        usd_books: Dict[str, dict] = {}
        online_counts: Dict[str, int] = {}
        universe_volumes: List[float] = []
        for p in products or []:
            try:
                base = str(p.get("base_currency_id") or "").upper()
                quote = str(p.get("quote_currency_id") or "").upper()
                if not base:
                    continue
                status = str(p.get("status") or "").lower()
                if status == "online":
                    online_counts[base] = online_counts.get(base, 0) + 1
                pid = str(p.get("product_id") or "").upper()
                if quote == "USD" and pid == f"{base}-USD":
                    usd_books[base] = p
                    try:
                        qvol = float(p.get("approximate_quote_24h_volume") or 0)
                    except (TypeError, ValueError):
                        qvol = 0
                    if qvol > 0:
                        universe_volumes.append(qvol)
            except Exception:
                continue

        for sym in wanted:
            ctx = BookContext(symbol=sym)
            book = usd_books.get(sym)
            if book is None:
                ctx.absent_from_catalog = True
                out[sym] = ctx
                continue
            ctx.book_status = str(book.get("status") or "").lower() or None
            ctx.trading_disabled = bool(book.get("trading_disabled"))
            ctx.restricted_modes = [
                k for k in RESTRICTED_BOOK_FLAGS if book.get(k) is True
            ]
            others = online_counts.get(sym, 0)
            if ctx.book_status == "online":
                others -= 1  # don't count the USD book itself
            ctx.other_online_books = max(others, 0)
            try:
                mine = float(book.get("approximate_quote_24h_volume") or 0)
            except (TypeError, ValueError):
                mine = 0
            if mine > 0 and universe_volumes:
                at_or_below = sum(1 for v in universe_volumes if v <= mine)
                ctx.volume_rank_pctile_24h = at_or_below / len(universe_volumes) * 100
            out[sym] = ctx
    except Exception as e:
        logger.debug(f"delist metrics: book context build failed: {e}")
        return {}
    return out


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

    # Book/catalog signals — the catalog answered, so these are data, not gaps.
    if m.absent_from_catalog:
        reasons.append("no longer listed on Coinbase (USD book gone from catalog)")
        return True, reasons
    if m.book_status is not None and m.book_status != "online":
        reasons.append(f"USD book status={m.book_status} (winding down)")
        return True, reasons
    if m.trading_disabled:
        reasons.append("USD book trading disabled")
        return True, reasons
    if m.restricted_modes:
        reasons.append(f"restricted modes: {','.join(m.restricted_modes)}")
    if m.other_online_books is not None and m.other_online_books == 0:
        reasons.append("sole remaining book (all other pairs gone)")
    pct = m.volume_rank_pctile_24h
    if pct is not None and pct <= t["min_volume_rank_pctile_24h"]:
        reasons.append(f"bottom {pct:.1f}th percentile of USD-book volume (regime-relative)")

    flagged = low_volume or len(reasons) >= 2
    return flagged, reasons


@with_caller(CALLER_DELIST_RISK)
async def compute_coin_metrics(
    product_id: str, book_ctx: Optional[BookContext] = None,
    supply: Optional[SupplyInfo] = None,
) -> CoinMetrics:
    """Best-effort metrics for a product. Primary (volume_24h_usd) drives
    has_data; secondaries (candle-derived, spread) are None on failure so a
    data hiccup never produces a false flag. book_ctx (from fetch_book_context)
    layers catalog signals on top; absence from a successfully-fetched catalog
    IS data, so it sets has_data by itself. supply (CoinGecko) feeds the
    low_circulating collapse signal, dropped if its price contradicts ours."""
    m = CoinMetrics(product_id=product_id)
    if book_ctx is not None:
        m.absent_from_catalog = book_ctx.absent_from_catalog
        m.book_status = book_ctx.book_status
        m.trading_disabled = book_ctx.trading_disabled
        m.restricted_modes = list(book_ctx.restricted_modes)
        m.other_online_books = book_ctx.other_online_books
        m.volume_rank_pctile_24h = book_ctx.volume_rank_pctile_24h
        if book_ctx.absent_from_catalog:
            m.has_data = True
    try:
        stats = await public_endpoints.get_product_stats(product_id)
        price = await public_endpoints.get_current_price(product_id)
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
        candles = await public_endpoints.get_candles(
            product_id, now - _CANDLE_HISTORY_DAYS * _SECONDS_PER_DAY, now, granularity="ONE_DAY"
        )
        # candle: {start, low, high, open, close, volume}. Order oldest→newest.
        ordered = sorted(
            (c for c in candles if c.get("close") and c.get("volume") is not None),
            key=lambda c: int(c["start"]),
        )
        full_daily = [(float(c["close"]), float(c["volume"]) * float(c["close"])) for c in ordered]
        m.collapse = compute_collapse_signals(
            full_daily, m.volume_24h_usd, supply_ratio=usable_ratio(supply, price),
        )
        recent = full_daily[-_DELIST_WINDOW_DAYS:]
        daily_usd = [v for _, v in recent]
        closes = [c for c, _ in recent]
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
