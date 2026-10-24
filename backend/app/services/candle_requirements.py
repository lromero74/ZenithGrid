"""Authoritative candle history requirements shared by REST and streaming monitors."""

from collections.abc import Iterable, Mapping
from typing import Any

from app.strategies import StrategyRegistry
from app.strategies.safety_order_spacing import atr_spacing_enabled
from app.utils.candle_utils import SYNTHETIC_LOOKBACK_LIMITS, TIMEFRAME_MAP, get_timeframes_for_phases


BATCH_CANDLE_REQUIREMENTS = (
    ("FIVE_MINUTE", 100),
    ("ONE_MINUTE", 200),
    ("THREE_MINUTE", 99),
    ("TEN_MINUTE", 100),
    ("ONE_HOUR", 100),
    ("FIFTEEN_MINUTE", 100),
    ("FOUR_HOUR", 74),
)

INDICATOR_WARMUP_LOOKBACKS = {
    "ONE_MINUTE": 200,
    "THREE_MINUTE": 200,
    "FIVE_MINUTE": 200,
    "TEN_MINUTE": 150,
    "FIFTEEN_MINUTE": 150,
    "THIRTY_MINUTE": 100,
    "ONE_HOUR": 100,
    "TWO_HOUR": 100,
    "FOUR_HOUR": 100,
    "SIX_HOUR": 100,
    "ONE_DAY": 100,
}


def build_bot_candle_requirements(
    bot: Any,
    trading_pairs: Iterable[str],
    *,
    strategy_config: Mapping[str, Any] | None = None,
) -> dict[tuple[str, str], int]:
    """Return one bot's static candle requirements without fair-slice or due-cycle gates."""
    pairs = tuple(dict.fromkeys(product_id for product_id in trading_pairs if product_id))
    if bot.strategy_type == "bull_flag" or not pairs:
        return {}
    config = dict(strategy_config) if strategy_config is not None else (bot.strategy_config or {})
    strategy_type = "indicator_based" if bot.strategy_type == "conditional_dca" else bot.strategy_type
    strategy = StrategyRegistry.get_strategy(strategy_type, {**config, "user_id": bot.user_id})
    if hasattr(strategy, "analyze_multiple_pairs_batch") and len(pairs) > 1:
        timeframe_lookbacks = dict(BATCH_CANDLE_REQUIREMENTS)
    else:
        phases = ["base_order_conditions", "safety_order_conditions", "take_profit_conditions"]
        if config.get("indicators") or any(config.get(phase) for phase in phases):
            timeframes = get_timeframes_for_phases(config, phases)
            if not timeframes and config.get("timeframe"):
                timeframes = {config["timeframe"]}
            timeframe_lookbacks = {
                timeframe: min(
                    INDICATOR_WARMUP_LOOKBACKS.get(timeframe, 100),
                    SYNTHETIC_LOOKBACK_LIMITS.get(timeframe, INDICATOR_WARMUP_LOOKBACKS.get(timeframe, 100)),
                )
                for timeframe in timeframes
            }
        else:
            timeframe = config.get("timeframe", "FIVE_MINUTE")
            timeframe_lookbacks = {timeframe: min(100, SYNTHETIC_LOOKBACK_LIMITS.get(timeframe, 100))}
    _add_atr_daily_requirement(timeframe_lookbacks, config)
    return {
        (product_id, timeframe): lookback
        for product_id in pairs
        for timeframe, lookback in timeframe_lookbacks.items()
    }


def build_phase_candle_requirements(
    bot: Any,
    product_id: str,
    positions: Iterable[Any],
    *,
    strategy_config: Mapping[str, Any] | None = None,
    entry_trade_level_totals: Mapping[int, int] | None = None,
) -> dict[tuple[str, str], int]:
    """Return the candle inputs consumed for the pair's currently applicable phases."""
    config = dict(strategy_config) if strategy_config is not None else (bot.strategy_config or {})
    active_positions = tuple(positions)
    if active_positions:
        phases = ["safety_order_conditions", "take_profit_conditions"]
        if base_order_phase_is_applicable(
            config, active_positions, entry_trade_level_totals=entry_trade_level_totals,
        ):
            phases.insert(0, "base_order_conditions")
    else:
        phases = ["base_order_conditions"]
    timeframes = get_timeframes_for_phases(config, phases)
    if not timeframes and config.get("timeframe"):
        timeframes = {config["timeframe"]}
    timeframe_lookbacks = {
        timeframe: min(
            INDICATOR_WARMUP_LOOKBACKS.get(timeframe, 100),
            SYNTHETIC_LOOKBACK_LIMITS.get(timeframe, INDICATOR_WARMUP_LOOKBACKS.get(timeframe, 100)),
        )
        for timeframe in timeframes
    }
    _add_atr_daily_requirement(timeframe_lookbacks, config)
    return {
        (product_id, timeframe): lookback
        for timeframe, lookback in timeframe_lookbacks.items()
    }


def _add_atr_daily_requirement(timeframe_lookbacks: dict[str, int], config: Mapping[str, Any]) -> None:
    """ATR SO spacing needs 14-day daily ATR, independent of condition timeframes."""
    if not atr_spacing_enabled(config):
        return
    timeframe_lookbacks["ONE_DAY"] = max(
        timeframe_lookbacks.get("ONE_DAY", 0),
        min(
            INDICATOR_WARMUP_LOOKBACKS.get("ONE_DAY", 100),
            SYNTHETIC_LOOKBACK_LIMITS.get("ONE_DAY", INDICATOR_WARMUP_LOOKBACKS.get("ONE_DAY", 100)),
        ),
    )


def base_order_phase_is_applicable(
    strategy_config: Mapping[str, Any],
    positions: Iterable[Any],
    *,
    entry_trade_level_totals: Mapping[int, int] | None = None,
) -> bool:
    """Return whether current same-pair positions permit another base-order deal."""
    from app.strategies.safety_order_calculator import effective_max_safety_orders
    from app.trading_engine.position_manager import all_positions_exhausted_safety_orders

    active_positions = tuple(positions)
    if not active_positions:
        return True
    max_same_pair = max(int(strategy_config.get("max_simultaneous_same_pair", 1) or 1), 1)
    return (
        len(active_positions) < max_same_pair
        and all_positions_exhausted_safety_orders(
            active_positions,
            effective_max_safety_orders(dict(strategy_config)),
            entry_trade_level_totals=entry_trade_level_totals,
        )
    )


def merge_candle_requirements(
    requirement_sets: Iterable[Mapping[tuple[str, str], int]],
) -> dict[tuple[str, str], int]:
    """Merge bot requirements using the largest lookback for every public series."""
    merged: dict[tuple[str, str], int] = {}
    for requirements in requirement_sets:
        for (product_id, timeframe), lookback in requirements.items():
            if not product_id or timeframe not in TIMEFRAME_MAP or lookback <= 0:
                raise ValueError("candle requirements must use a product, supported timeframe, and positive lookback")
            key = (product_id, timeframe)
            merged[key] = max(merged.get(key, 0), lookback)
    return merged
