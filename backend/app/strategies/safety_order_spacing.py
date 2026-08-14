"""ATR-based safety-order spacing — single source of truth.

When ``volatility_multiplier`` is set and > 0, Safety Order 1 spacing is
``(14-day ATR / price) * 100 * multiplier``. Later SOs scale that base with
``safety_order_step_scale`` (same geometric series as static price_deviation).

Physical target prices are computed once from the base-order fill price and
hard-locked on the position. Open deals never recompute ATR.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from app.strategies.safety_order_calculator import effective_max_safety_orders

logger = logging.getLogger(__name__)

ATR_PERIOD = 14
ATR_INDICATOR_KEYS = ("ONE_DAY_atr_14", "atr_14")


def resolve_volatility_multiplier(config: Optional[Mapping[str, Any]]) -> Optional[float]:
    """Return a positive finite multiplier, or None when ATR spacing is off.

    Missing / non-numeric / <= 0 means use static ``price_deviation``. Existing
    bots without the key therefore keep their original spacing.
    """
    if not config:
        return None
    raw = config.get("volatility_multiplier")
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def atr_spacing_enabled(config: Optional[Mapping[str, Any]]) -> bool:
    """True when the stored bot config should fetch daily ATR and lock SO prices."""
    return resolve_volatility_multiplier(config) is not None


def calculate_atr(
    highs: Iterable[float],
    lows: Iterable[float],
    closes: Iterable[float],
    period: int = ATR_PERIOD,
) -> Optional[float]:
    """Wilder 14-period Average True Range. Returns None when not computable."""
    high_list = [float(v) for v in highs]
    low_list = [float(v) for v in lows]
    close_list = [float(v) for v in closes]
    n = min(len(high_list), len(low_list), len(close_list))
    if period <= 0 or n < period + 1:
        return None

    true_ranges: List[float] = []
    for i in range(1, n):
        high = high_list[i]
        low = low_list[i]
        prev_close = close_list[i - 1]
        true_ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))

    if len(true_ranges) < period:
        return None

    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period
    if not math.isfinite(atr) or atr < 0:
        return None
    return atr


def atr_pct(atr: float, current_price: float) -> Optional[float]:
    """Normalize daily ATR to a percent of the current price. None if not computable."""
    try:
        atr_value = float(atr)
        price = float(current_price)
    except (TypeError, ValueError):
        return None
    if price <= 0 or atr_value < 0 or not math.isfinite(atr_value) or not math.isfinite(price):
        return None
    return (atr_value / price) * 100.0


def base_deviation_pct(atr_percent: float, multiplier: float) -> Optional[float]:
    """SO1 spacing = ATR% * volatility multiplier."""
    try:
        pct = float(atr_percent)
        mult = float(multiplier)
    except (TypeError, ValueError):
        return None
    if pct < 0 or mult <= 0 or not math.isfinite(pct) or not math.isfinite(mult):
        return None
    return pct * mult


def cumulative_so_deviation_pct(
    base_dev: float, step_scale: float, order_number: int,
) -> float:
    """Cumulative % move from entry to reach SO ``order_number`` (1-based).

    Same closed-form geometric series as ``IndicatorBasedStrategy.calculate_safety_order_price``.
    """
    if order_number <= 0:
        return 0.0
    if step_scale == 1.0:
        return base_dev * order_number
    return base_dev * (step_scale ** order_number - 1.0) / (step_scale - 1.0)


def safety_order_price_from_deviation(
    entry_price: float,
    total_deviation_pct: float,
    direction: str = "long",
) -> float:
    """Convert a cumulative deviation % into a trigger price."""
    if direction == "short":
        return entry_price * (1.0 + total_deviation_pct / 100.0)
    return entry_price * (1.0 - total_deviation_pct / 100.0)


def extract_daily_atr(signal_data: Optional[Mapping[str, Any]]) -> Optional[float]:
    """Pull 14-day ATR from a strategy evaluation snapshot."""
    if not signal_data:
        return None
    indicators = signal_data.get("indicators")
    sources: List[Mapping[str, Any]] = []
    if isinstance(indicators, Mapping):
        sources.append(indicators)
    sources.append(signal_data)
    for source in sources:
        for key in ATR_INDICATOR_KEYS:
            raw = source.get(key)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0:
                return value
    return None


def build_safety_order_plan(
    *,
    entry_price: float,
    atr: float,
    multiplier: float,
    step_scale: float,
    max_orders: int,
    direction: str = "long",
    close_price: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Build a locked SO plan: ATR%, base deviation, and every physical target.

    ``close_price`` is the ATR% denominator (evaluation-time price). Defaults to
    ``entry_price`` (the fill) when the caller does not pass a separate close.
    """
    if entry_price <= 0 or max_orders < 0:
        return None
    denom = close_price if close_price is not None else entry_price
    percent = atr_pct(atr, denom)
    if percent is None:
        return None
    base_dev = base_deviation_pct(percent, multiplier)
    if base_dev is None:
        return None
    scale = float(step_scale) if step_scale else 1.0
    if not math.isfinite(scale) or scale <= 0:
        scale = 1.0

    targets: List[Dict[str, Any]] = []
    for order_number in range(1, max_orders + 1):
        total_dev = cumulative_so_deviation_pct(base_dev, scale, order_number)
        targets.append({
            "order_number": order_number,
            "deviation_pct": total_dev,
            "price": safety_order_price_from_deviation(entry_price, total_dev, direction),
        })

    return {
        "locked": True,
        "atr": float(atr),
        "atr_pct": percent,
        "close_price": float(denom),
        "entry_price": float(entry_price),
        "volatility_multiplier": float(multiplier),
        "base_deviation_pct": base_dev,
        "step_scale": scale,
        "direction": direction,
        "max_safety_orders": int(max_orders),
        "targets": targets,
        "locked_at": datetime.now(timezone.utc).isoformat(),
    }


def seed_safety_order_plan(
    position: Any,
    signal_data: Optional[Mapping[str, Any]],
    config: Optional[Mapping[str, Any]] = None,
) -> None:
    """Stash ATR% at strategy-evaluation / position-create time (not yet locked).

    Physical prices are filled in at base-order fill via ``lock_safety_order_plan``.
    No-ops if a plan is already present so we never overwrite a lock.
    """
    existing = getattr(position, "safety_order_plan", None)
    if existing:
        return
    cfg = dict(config or getattr(position, "strategy_config_snapshot", None) or {})
    multiplier = resolve_volatility_multiplier(cfg)
    atr = extract_daily_atr(signal_data)
    if multiplier is None or atr is None:
        return
    price = None
    if signal_data:
        try:
            price = float(signal_data.get("price") or 0)
        except (TypeError, ValueError):
            price = None
    if not price or price <= 0:
        indicators = (signal_data or {}).get("indicators") if signal_data else None
        if isinstance(indicators, Mapping):
            try:
                price = float(indicators.get("price") or 0)
            except (TypeError, ValueError):
                price = None
    if not price or price <= 0:
        return
    percent = atr_pct(atr, price)
    if percent is None:
        return
    base_dev = base_deviation_pct(percent, multiplier)
    if base_dev is None:
        return
    step_scale = float(cfg.get("safety_order_step_scale", 1.0) or 1.0)
    position.safety_order_plan = {
        "locked": False,
        "atr": float(atr),
        "atr_pct": percent,
        "close_price": float(price),
        "volatility_multiplier": float(multiplier),
        "base_deviation_pct": base_dev,
        "step_scale": step_scale,
        "direction": getattr(position, "direction", None) or "long",
        "max_safety_orders": effective_max_safety_orders(cfg),
        "targets": [],
    }


def lock_safety_order_plan(
    position: Any,
    fill_price: float,
    signal_data: Optional[Mapping[str, Any]] = None,
    config: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Hard-lock SO target prices at the base-order fill. Never updates a locked plan."""
    existing = getattr(position, "safety_order_plan", None)
    if isinstance(existing, Mapping) and existing.get("locked") and existing.get("targets"):
        return dict(existing)

    cfg = dict(config or getattr(position, "strategy_config_snapshot", None) or {})
    if not existing:
        seed_safety_order_plan(position, signal_data, cfg)
        existing = getattr(position, "safety_order_plan", None)

    multiplier = None
    atr = None
    close_price = None
    step_scale = float(cfg.get("safety_order_step_scale", 1.0) or 1.0)
    max_orders = effective_max_safety_orders(cfg)
    direction = getattr(position, "direction", None) or "long"

    if isinstance(existing, Mapping):
        multiplier = resolve_volatility_multiplier(existing) or resolve_volatility_multiplier(cfg)
        atr = existing.get("atr")
        close_price = existing.get("close_price")
        step_scale = float(existing.get("step_scale") or step_scale)
        max_orders = int(existing.get("max_safety_orders") or max_orders)
        direction = existing.get("direction") or direction
    else:
        multiplier = resolve_volatility_multiplier(cfg)
        atr = extract_daily_atr(signal_data)

    if multiplier is None:
        return None
    if atr is None:
        atr = extract_daily_atr(signal_data)
    if atr is None or fill_price <= 0:
        logger.warning(
            "ATR safety-order lock skipped for position %s: atr=%s fill=%s",
            getattr(position, "id", "?"), atr, fill_price,
        )
        return None

    plan = build_safety_order_plan(
        entry_price=float(fill_price),
        atr=float(atr),
        multiplier=float(multiplier),
        step_scale=step_scale,
        max_orders=max_orders,
        direction=direction,
        close_price=float(close_price) if close_price else None,
    )
    if plan is None:
        return None
    position.safety_order_plan = plan
    logger.info(
        "Locked ATR safety-order plan for position %s: ATR%%=%.4f base_dev=%.4f SOs=%d",
        getattr(position, "id", "?"),
        plan["atr_pct"],
        plan["base_deviation_pct"],
        len(plan["targets"]),
    )
    return plan


def target_price_from_plan(
    plan: Optional[Mapping[str, Any]],
    order_number: int,
    entry_price: Optional[float] = None,
    direction: Optional[str] = None,
) -> Optional[float]:
    """Return the locked (or derived-from-locked-ATR) trigger for ``order_number``.

    Stored targets win. Extra levels (e.g. a later max-SO bump) are derived from
    the locked ``base_deviation_pct`` / ``step_scale`` — ATR is never recomputed.
    """
    if not isinstance(plan, Mapping) or order_number <= 0:
        return None
    for target in plan.get("targets") or []:
        if int(target.get("order_number") or 0) == order_number:
            price = target.get("price")
            if price is not None:
                return float(price)

    base_dev = plan.get("base_deviation_pct")
    if base_dev is None:
        return None
    try:
        base_dev_f = float(base_dev)
        scale = float(plan.get("step_scale") or 1.0)
    except (TypeError, ValueError):
        return None
    ref = entry_price if entry_price and entry_price > 0 else plan.get("entry_price")
    try:
        ref_f = float(ref or 0)
    except (TypeError, ValueError):
        return None
    if ref_f <= 0:
        return None
    side = direction or plan.get("direction") or "long"
    total_dev = cumulative_so_deviation_pct(base_dev_f, scale, order_number)
    return safety_order_price_from_deviation(ref_f, total_dev, side)
