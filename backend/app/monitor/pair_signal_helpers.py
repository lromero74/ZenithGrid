"""REST decision-observation, trend-stash and synthetic-candle helpers.

Leaf helpers split out of pair_processor.py to keep that module under the
file-size cap. Behavior is unchanged.
"""

import logging
from datetime import timezone
from typing import Any, List, Optional

from app.market_stream.decision_comparison import (
    StrategyAnalysisObservation,
    candle_input_fingerprint,
    decision_state_fingerprint,
    strategy_decision_fingerprint,
    strategy_signal_names,
)
from app.market_stream.execution_fence import execution_decision_from_candles
from app.market_stream.shadow_state import ShadowRoute
from app.models import Bot, Position
from app.services.candle_requirements import build_phase_candle_requirements
from app.strategies.indicator_based_helpers import needs_aggregate_indicators
from app.trading_engine.execution_mode import strategy_needs_live_spread
from app.utils.candle_utils import TIMEFRAME_MAP
from app.utils.timeutil import utcnow, utcnow_epoch

logger = logging.getLogger(__name__)


def _submit_rest_decision_observation(
    monitor: Any,
    bot: Bot,
    product_id: str,
    signal_data: Optional[dict],
    current_price: float,
    candles_by_timeframe: dict,
    all_pair_positions: List[Position],
    strategy_config: dict,
    previous_indicators: Optional[dict],
    position_context: Optional[dict],
    *,
    pre_analyzed_signal: Optional[dict],
) -> None:
    recorder = getattr(monitor, "_rest_decision_recorder", None)
    if recorder is None or not callable(getattr(recorder, "submit", None)):
        return
    try:
        if bot.strategy_type not in {"conditional_dca", "indicator_based"} or pre_analyzed_signal is not None:
            recorder.record_not_comparable()
            return
        if len(all_pair_positions) > 1 or strategy_needs_live_spread(bot.strategy_type, strategy_config):
            recorder.record_not_comparable()
            return
        needs = needs_aggregate_indicators(
            strategy_config.get("base_order_conditions", []),
            strategy_config.get("safety_order_conditions", []),
            strategy_config.get("take_profit_conditions", []),
        )
        if (
            needs["ai_buy"]
            or needs["ai_sell"]
            or needs["fear_greed"]
            or strategy_config.get("max_hold_hours")
            or strategy_config.get("speculative_max_hold_hours")
        ):
            recorder.record_not_comparable()
            return
        timeframes = tuple(
            timeframe
            for timeframe, values in candles_by_timeframe.items()
            if timeframe in TIMEFRAME_MAP and isinstance(values, (list, tuple)) and values
        )
        if not timeframes:
            raise ValueError("REST decision comparison has no candle timeframes")
        execution_decision = execution_decision_from_candles(
            account_id=bot.account_id,
            bot_id=bot.id,
            category_user_id=bot.user_id,
            product_id=product_id,
            candles_by_timeframe=candles_by_timeframe,
            as_of_timestamp=int(utcnow_epoch()),
            allow_trailing_open=True,
        )
        trigger_timeframe = execution_decision.timeframe
        candle_start = execution_decision.candle_start
        as_of_end = candle_start + TIMEFRAME_MAP[trigger_timeframe]
        bot_requirements = build_phase_candle_requirements(
            bot,
            product_id,
            all_pair_positions,
            strategy_config=strategy_config,
        )
        requirements = {
            timeframe: bot_requirements[(product_id, timeframe)]
            for timeframe in timeframes
            if (product_id, timeframe) in bot_requirements
        }
        if set(requirements) != set(timeframes):
            raise ValueError("REST decision comparison candle requirements are incomplete")
        if any(len(candles_by_timeframe[timeframe]) != lookback for timeframe, lookback in requirements.items()):
            raise ValueError("REST decision comparison candle history differs from the analyzed input")
        fingerprints = {
            "input": candle_input_fingerprint(
                product_id,
                candles_by_timeframe,
                requirements,
                as_of_end=as_of_end,
                current_price=current_price,
            ),
            "config": decision_state_fingerprint("config", strategy_config),
            "prior": decision_state_fingerprint("prior", previous_indicators),
            "position": decision_state_fingerprint("position", position_context),
            "decision": strategy_decision_fingerprint(signal_data),
        }
        recorder.submit(StrategyAnalysisObservation(
            route=ShadowRoute(
                account_id=bot.account_id,
                bot_id=bot.id,
                category_user_id=bot.user_id,
                product_id=product_id,
                timeframe=trigger_timeframe,
            ),
            candle_start=candle_start,
            source="rest",
            input_fingerprint=fingerprints["input"],
            config_fingerprint=fingerprints["config"],
            prior_fingerprint=fingerprints["prior"],
            position_fingerprint=fingerprints["position"],
            decision_fingerprint=fingerprints["decision"],
            strategy_signals=strategy_signal_names(signal_data),
            observed_at=utcnow().replace(tzinfo=timezone.utc),
        ))
    except Exception as exc:
        recorder.record_not_comparable()
        monitor._decision_comparison_not_comparable = (
            getattr(monitor, "_decision_comparison_not_comparable", 0) + 1
        )
        logger.debug("REST decision comparison observation skipped for %s: %s", product_id, exc)


def _stash_trend_direction(signal_data: dict, strategy_config: dict, candles_by_timeframe: dict) -> None:
    """Stash the configured trend timeframe's direction on the signal.

    Conditions-contract Phase 1 input for trend alignment: pure read of
    already-loaded candles, no fetch, never blocks. Missing timeframe or
    unreadable candles leave no key, which the funnel records as nodata.
    Never raises: a stash failure must not break the pair task.
    """
    try:
        if not signal_data or not signal_data.get("base_order_signal"):
            return
        trend_tf = (strategy_config or {}).get("trend_timeframe")
        if not trend_tf:
            return
        tf_candles = (candles_by_timeframe or {}).get(trend_tf)
        if not tf_candles:
            return
        from app.utils.entry_gates import trend_direction
        signal_data["trend_direction"] = trend_direction(tf_candles)
        signal_data["trend_timeframe"] = trend_tf
    except Exception:
        logger.debug("trend stash failed; continuing without it", exc_info=True)


def _check_synthetic_candle_threshold(signal_data: dict, strategy_config: dict, product_id: str) -> Optional[dict]:
    """Check if gap-filled candle percentage exceeds threshold. Returns skip-result or None."""
    max_synthetic_pct = strategy_config.get("max_synthetic_pct")
    if max_synthetic_pct is None or not signal_data or "indicators" not in signal_data:
        return None

    indicators_snap = signal_data["indicators"]
    gap_fill = indicators_snap.get("gap_fill_pct")
    if gap_fill is None:
        for key, val in indicators_snap.items():
            if key.endswith("_gap_fill_pct") and val is not None:
                gap_fill = val
                break

    if gap_fill is not None and gap_fill > max_synthetic_pct:
        logger.warning(
            f"  Skipping {product_id}: gap_fill_pct={gap_fill:.1f}%"
            f" > max_synthetic_pct={max_synthetic_pct}%"
        )
        return {
            "action": "none",
            "reason": f"Synthetic candle % too high ({gap_fill:.1f}% > {max_synthetic_pct}%)",
        }
    return None
