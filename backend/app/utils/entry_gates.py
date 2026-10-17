"""Shared entry-gate checks: conditions that must hold before a NEW base order.

Each gate here is referenced by the conditions contract
(backend/tests/contract/test_conditions_contract.py) and enforced in the
entry funnel (``signal_processor.buy_decision``) plus every independent
entry path. Gates fail CLOSED: when the underlying data is unavailable the
entry is blocked with an explicit reason rather than waved through.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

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
    if not threshold or threshold <= 0:
        return False, ""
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
        return True, reason
    if volume < threshold:
        reason = (
            f"{product_id} 24h volume {volume:.2f} below minimum {threshold:.2f}; "
            "no new base order"
        )
        logger.info("  ⏭️  %s", reason)
        return True, reason
    return False, ""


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
