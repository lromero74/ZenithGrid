"""Shared entry-gate checks: conditions that must hold before a NEW base order.

Each gate here is referenced by the conditions contract
(backend/tests/contract/test_conditions_contract.py) and enforced in the
entry funnel (``signal_processor.buy_decision``) plus every independent
entry path. Gates fail CLOSED: when the underlying data is unavailable the
entry is blocked with an explicit reason rather than waved through.
"""

import logging
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Stored under this key in a position's strategy_config_snapshot.
ENTRY_VOLUME_GATE_SNAPSHOT_KEY = "entry_volume_gate"

#: Stored when no entry path evaluated the gate for the position.
VOLUME_GATE_NOT_EVALUATED = {"enabled": False, "note": "not evaluated"}


def with_volume_gate_audit(
    config: Optional[Dict[str, Any]], audit: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Copy a bot config into a position snapshot carrying the gate audit.

    Never mutates the bot's live config. Scalars only; no schema change.
    """
    snapshot = dict(config) if config else {}
    snapshot[ENTRY_VOLUME_GATE_SNAPSHOT_KEY] = (
        audit if audit is not None else dict(VOLUME_GATE_NOT_EVALUATED)
    )
    return snapshot


# Phase 1 (warn-only telemetry) vs Phase 2 (hard block) for the confluence
# and trend-alignment gates. Phase 1 logs would-block decisions without
# stopping entries; flipping to True arms the release-and-block path in
# _decide_buy. Tracked by the conditions-contract pending entries.
ENTRY_GATE_ENFORCE = False


async def check_min_daily_volume(
    exchange: Any, product_id: str, threshold: float
) -> Tuple[bool, str]:
    """Return (blocked, reason) for the minimum-daily-volume gate.

    A non-positive threshold disables the gate. Compared in QUOTE
    currency (thresholds are set as X USDC/BTC); base-unit volume_24h
    must never be compared directly. A stats failure blocks the entry
    fail-closed: an unmeasurable condition must not read as satisfied.
    """
    blocked, reason, _ = await check_min_daily_volume_with_audit(
        exchange, product_id, threshold
    )
    return blocked, reason


async def check_min_daily_volume_with_audit(
    exchange: Any, product_id: str, threshold: float
) -> Tuple[bool, str, Dict[str, Any]]:
    """Gate plus the audit record for the position snapshot.

    Returns (blocked, reason, audit) where audit carries threshold,
    observed_quote_volume_24h, median_7d_quote_volume (None until the
    robust measure lands), spread_pct (None until it lands), enabled,
    and evaluated_at_utc. Scalars only.
    """
    if not threshold or threshold <= 0:
        return False, "", dict(VOLUME_GATE_NOT_EVALUATED)
    try:
        stats: Dict[str, Any] = await exchange.get_product_stats(product_id)
        # Thresholds are quote currency (UI: "X USDC/BTC daily volume");
        # volume_24h is base units and must never be compared directly.
        quote_volume = stats.get("quote_volume_24h")
        if quote_volume is None:
            raise ValueError("quote_volume_24h missing from product stats")
        volume = float(quote_volume or 0.0)
    except Exception as exc:
        reason = f"{product_id} volume stats unavailable ({exc}); entry blocked"
        logger.warning("  🚫 %s", reason)
        return True, reason, {
            "threshold": threshold,
            "observed_quote_volume_24h": None,
            "median_7d_quote_volume": None,
            "spread_pct": None,
            "enabled": True,
            "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    audit = {
        "threshold": threshold,
        "observed_quote_volume_24h": volume,
        "median_7d_quote_volume": None,
        "spread_pct": None,
        "enabled": True,
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    if volume < threshold:
        reason = (
            f"{product_id} 24h volume {volume:.2f} below minimum {threshold:.2f}; "
            "no new base order"
        )
        logger.info("  ⏭️  %s", reason)
        return True, reason, audit
    return False, "", audit


def effective_confluence_threshold(config: Dict[str, Any]) -> float:
    """One knob for AI confidence and indicator confluence.

    ``min_confluence_score`` wins when set; otherwise the legacy
    ``ai_min_confluence_score`` applies. Zero/absent means the gate is off.
    """
    if not config:
        return 0.0
    try:
        primary = float(config.get("min_confluence_score", 0) or 0)
    except (TypeError, ValueError):
        primary = 0.0
    if primary > 0:
        return primary
    try:
        return float(config.get("ai_min_confluence_score", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def compute_confluence_score(signal_data: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """Score entry agreement 0-100, or (None, reason) when unevaluable.

    Indicator path: 100 * passing / total over the base-order condition
    details the strategy already evaluated. Safety/TP details are
    position management, not entry agreement, and are excluded. AI path:
    the AI's own confidence (``ai_confidence`` indicator) IS its
    confluence. Empty details mean no agreement can be demanded.
    """
    if not signal_data:
        return None, "no signal data"
    indicators = signal_data.get("indicators") or {}
    ai_confidence = indicators.get("ai_confidence")
    if ai_confidence is not None:
        try:
            return float(ai_confidence), "ai_confidence"
        except (TypeError, ValueError):
            pass
    details = (signal_data.get("condition_details") or {}).get("base_order") or []
    results = [d.get("result") for d in details if isinstance(d, dict) and isinstance(d.get("result"), bool)]
    if not results:
        return None, "no base-order condition details"
    return 100.0 * sum(results) / len(results), f"{sum(results)}/{len(results)} groups passing"


def _candle_closes(candles: List[Dict[str, Any]]) -> List[float]:
    closes = []
    for candle in candles or []:
        if not isinstance(candle, dict):
            continue
        for key in ("close", "c"):
            if key in candle:
                try:
                    closes.append(float(candle[key]))
                except (TypeError, ValueError):
                    pass
                break
    return closes


#: Config key opting a bot into the 7-day-median robust volume measure.
VOLUME_GATE_USE_7D_MEDIAN = "volume_gate_use_7d_median"

#: Config key capping the entry spread in percent (0 = off).
MAX_ENTRY_SPREAD_PCT = "max_entry_spread_pct"

#: Minimum completed daily candles required for the median measure.
MIN_DAILY_HISTORY_DAYS = 5

#: How many daily candles to request (7 completed + the partial current day).
DAILY_HISTORY_LOOKBACK_DAYS = 8


def _candle_start_epoch(candle: Dict[str, Any]) -> Optional[int]:
    try:
        return int(float(candle.get("start", 0) or 0))
    except (TypeError, ValueError):
        return None


def _daily_quote_volume(candle: Dict[str, Any]) -> Optional[float]:
    """Quote volume of one daily candle: base volume x typical price."""
    try:
        volume = float(candle.get("volume", 0) or 0)
        high = float(candle.get("high", 0) or 0)
        low = float(candle.get("low", 0) or 0)
        close = float(candle.get("close", 0) or 0)
    except (TypeError, ValueError):
        return None
    if volume <= 0 or high <= 0 or low <= 0 or close <= 0:
        return None
    return volume * (high + low + close) / 3.0


async def fetch_7d_median_quote_volume(
    exchange: Any, product_id: str
) -> Tuple[Optional[float], str]:
    """Median of the last 7 COMPLETED daily quote volumes.

    Daily candles come from the exchange's ONE_DAY series, cached for a full
    day (CANDLE_CACHE_TTL["ONE_DAY"]) since completed history never changes.
    Returns (median, "") or (None, reason); fewer than 5 usable completed
    days fail closed.
    """
    from app.cache import api_cache
    from app.constants import CANDLE_CACHE_TTL

    cache_key = f"entry_gate_daily_volumes:{product_id}"

    async def _fetch() -> List[List[float]]:
        now = int(time.time())
        candles = await exchange.get_candles(
            product_id, now - DAILY_HISTORY_LOOKBACK_DAYS * 86400, now, "ONE_DAY"
        )
        midnight = now - (now % 86400)
        completed: List[List[float]] = []
        for candle in candles or []:
            if not isinstance(candle, dict):
                continue
            start = _candle_start_epoch(candle)
            if start is None or start >= midnight:
                continue
            quote_volume = _daily_quote_volume(candle)
            if quote_volume is None:
                continue
            completed.append([float(start), quote_volume])
        completed.sort(key=lambda row: row[0])
        return completed[-7:]

    try:
        completed = await api_cache.get_or_fetch(
            cache_key, _fetch, CANDLE_CACHE_TTL.get("ONE_DAY", 86400)
        )
    except Exception as exc:
        reason = f"{product_id} daily volume history unavailable ({exc}); entry blocked"
        logger.warning("  🚫 %s", reason)
        return None, reason
    if not isinstance(completed, list) or len(completed) < MIN_DAILY_HISTORY_DAYS:
        count = len(completed) if isinstance(completed, list) else 0
        reason = (
            f"{product_id} only {count} completed daily candles "
            f"(need {MIN_DAILY_HISTORY_DAYS}); entry blocked"
        )
        logger.warning("  🚫 %s", reason)
        return None, reason
    return statistics.median(row[1] for row in completed), ""


def _book_level_price(level: Any) -> Optional[float]:
    if isinstance(level, dict):
        raw = level.get("price", 0)
    elif isinstance(level, (list, tuple)) and level:
        raw = level[0]
    else:
        return None
    try:
        price = float(raw or 0)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


async def fetch_entry_spread_pct(
    exchange: Any, product_id: str
) -> Tuple[Optional[float], str]:
    """Current (ask-bid)/mid*100 from the Level-2 book (2s cache, fresh enough).

    Returns (spread_pct, "") or (None, reason); missing book data fails
    closed — an unmeasurable spread must not read as tight.
    """
    try:
        book = await exchange.get_product_book(product_id, limit=5)
    except Exception as exc:
        reason = f"{product_id} order book unavailable ({exc}); entry blocked"
        logger.warning("  🚫 %s", reason)
        return None, reason
    pricebook = book.get("pricebook", book) if isinstance(book, dict) else {}
    bids = pricebook.get("bids", []) if isinstance(pricebook, dict) else []
    asks = pricebook.get("asks", []) if isinstance(pricebook, dict) else []
    bid = _book_level_price(bids[0]) if bids else None
    ask = _book_level_price(asks[0]) if asks else None
    if bid is None or ask is None or ask < bid:
        reason = f"{product_id} order book has no usable bid/ask; entry blocked"
        logger.warning("  🚫 %s", reason)
        return None, reason
    mid = (bid + ask) / 2.0
    return (ask - bid) / mid * 100.0, ""


async def evaluate_entry_volume_gate(
    exchange: Any,
    product_id: str,
    config: Optional[Dict[str, Any]],
    *,
    is_paper: Optional[bool] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    """ONE authoritative entry volume gate: (blocked, reason, audit).

    Stages, cheapest first, each opt-in except the base 24h threshold:
    0. Real-money safeguard (``is_paper is False``): a real-account bot with
       ``min_daily_volume`` unset or non-positive and without
       ``allow_unrestricted_volume: true`` is blocked fail-closed. Paper
       accounts are unchanged; ``is_paper=None`` skips the safeguard.
    1. ``min_daily_volume`` against the 24h quote volume (existing behavior).
    2. ``volume_gate_use_7d_median``: effective volume is min(observed 24h,
       median of the last 7 completed daily quote volumes); under 5 days of
       history blocks fail-closed. Skipped when the threshold is off.
    3. ``max_entry_spread_pct`` (> 0): blocks when the book spread exceeds it;
       missing book data blocks fail-closed. Runs even with no volume
       threshold, so a spread-only config still gates.
    Options run only when set, only for new base orders; with all off this
    costs exactly the one product-stats call the base gate always made
    (zero calls when the threshold itself is off).
    """
    config = config or {}
    try:
        threshold = float(config.get("min_daily_volume", 0) or 0)
    except (TypeError, ValueError):
        threshold = 0.0
    if is_paper is False and threshold <= 0:
        if config.get("allow_unrestricted_volume", False) is not True:
            reason = (
                "real-account bot has no min_daily_volume; set one or "
                "allow_unrestricted_volume"
            )
            logger.info("  ⏭️  %s %s", product_id, reason)
            return True, reason, {
                "threshold": threshold,
                "observed_quote_volume_24h": None,
                "median_7d_quote_volume": None,
                "spread_pct": None,
                "enabled": True,
                "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
    blocked, reason, audit = await check_min_daily_volume_with_audit(
        exchange, product_id, threshold
    )
    if blocked:
        return blocked, reason, audit
    try:
        max_spread = float(config.get(MAX_ENTRY_SPREAD_PCT, 0) or 0)
    except (TypeError, ValueError):
        max_spread = 0.0
    if threshold <= 0:
        # No volume threshold: the 24h and median stages are meaningless, but
        # the spread stage still runs when its key is set. Anything else costs
        # zero calls.
        if max_spread <= 0:
            return False, "", audit
        audit = {
            "threshold": threshold,
            "observed_quote_volume_24h": None,
            "median_7d_quote_volume": None,
            "spread_pct": None,
            "enabled": True,
            "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    elif config.get(VOLUME_GATE_USE_7D_MEDIAN):
        median, median_reason = await fetch_7d_median_quote_volume(exchange, product_id)
        if median is None:
            audit["median_7d_quote_volume"] = None
            return True, median_reason, audit
        audit["median_7d_quote_volume"] = median
        effective = min(audit["observed_quote_volume_24h"] or 0.0, median)
        if effective < threshold:
            reason = (
                f"{product_id} robust volume {effective:.2f} "
                f"(24h {audit['observed_quote_volume_24h']:.2f}, "
                f"7d median {median:.2f}) below minimum {threshold:.2f}; "
                "no new base order"
            )
            logger.info("  ⏭️  %s", reason)
            return True, reason, audit
    if max_spread > 0:
        spread, spread_reason = await fetch_entry_spread_pct(exchange, product_id)
        audit["spread_pct"] = spread
        if spread is None:
            return True, spread_reason, audit
        if spread > max_spread:
            reason = (
                f"{product_id} spread {spread:.2f}% above maximum {max_spread:.2f}%; "
                "no new base order"
            )
            logger.info("  ⏭️  %s", reason)
            return True, reason, audit
    return False, "", audit


def trend_direction(candles: List[Dict[str, Any]]) -> str:
    """Direction of travel: sign(last - first close) over the series.

    Returns "up", "down", "flat" (no trend to fight), or "nodata" when
    fewer than two readable closes exist.
    """
    closes = _candle_closes(candles)
    if len(closes) < 2:
        return "nodata"
    if closes[-1] > closes[0]:
        return "up"
    if closes[-1] < closes[0]:
        return "down"
    return "flat"


def trend_allows_entry(direction: str, trend: str) -> bool:
    """Long needs an up trend, short needs down; flat passes (no trend to
    fight); nodata never blocks in Phase 1 telemetry (recorded instead)."""
    if trend in ("flat", "nodata"):
        return True
    if direction == "short":
        return trend == "down"
    return trend == "up"
