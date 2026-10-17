"""
Pair Processor for Multi-Bot Monitor

Handles processing of signals for a single bot/pair combination.
Extracted from MultiBotMonitor.process_bot_pair().

Phases:
  1. _resolve_strategy() - Get positions, resolve config, create strategy instance
  2. _fetch_market_data() - Fetch candles by timeframe (or use pre-fetched data)
  3. _analyze_signal() - Run strategy analysis (pre-analyzed, technical-only, or full)
  4. _log_signal_decisions() - Log AI decisions and indicator evaluations
  5. _execute_trades() - Process existing positions and open new deals
"""

import asyncio
import contextlib
from datetime import datetime, timezone
import logging
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import api_cache
from app.coinbase_api.public_market_data import held_position_requests
from app.config import settings
from app.constants import KNOWN_DEAD_HELD_REPROBE_SECONDS, KNOWN_DEAD_PAIR_COOLDOWN_SECONDS
from app.models import Bot, Position
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.decision_comparison import (
    StrategyAnalysisObservation,
    candle_input_fingerprint,
    decision_state_fingerprint,
    position_decision_context,
    strategy_decision_fingerprint,
    strategy_signal_names,
)
from app.market_stream.entry_authorizer import (
    EntryAuthorizationSession,
    build_rest_entry_authorization_session,
)
from app.market_stream.execution_fence import execution_decision_from_candles
from app.market_stream.shadow_state import ShadowRoute
from app.services.stream_account_service import stream_account_eligible
from app.market_stream.ownership import rest_owns_new_entries
from app.services.candle_requirements import base_order_phase_is_applicable, build_phase_candle_requirements
from app.trading_engine.execution_mode import strategy_needs_live_spread, ticker_spread_pct
from app.services.indicator_log_service import log_indicator_evaluation
from app.services.pnl_service import calculate_profit
from app.services.strategy_config import build_effective_strategy_config
from app.strategies import StrategyRegistry
from app.strategies.indicator_based_helpers import needs_aggregate_indicators
from app.strategies.safety_order_calculator import (
    count_deployed_safety_orders,
    effective_max_safety_orders,
    entry_trades_for_position,
)
from app.trading_engine.trading_engine_v2 import StrategyTradingEngine
from app.utils.candle_utils import TIMEFRAME_MAP
from app.utils.timeutil import utcnow, utcnow_epoch

logger = logging.getLogger(__name__)

# Per-pair market-data fetch budget (seconds). Cold-cache candle fetches and
# the live-spread ticker all queue through the shared public-REST lane, where
# one stalled upstream call (10s timeout x2 + retry ~= 20s) would otherwise eat
# the pair task's whole budget and mass-expire pair tasks. Exceeding this
# budget fails OPEN to a hold (previous indicators untouched) — never to a
# no-decision error.
PAIR_FETCH_BUDGET_SECONDS = 25.0
# Live-spread ticker cache TTL (seconds). The spread is enrichment-only and all
# bots read the same public book, so one fetch serves every pair in the window.
SPREAD_TICKER_CACHE_TTL_SECONDS = 5
# Spread-ticker sub-budget (seconds). The spread fetch runs AFTER the market-
# data fetch, so giving it the full pair budget would double the worst-case
# pair time (25s + 25s). Enrichment-only data gets a small slice: on expiry
# the spread is skipped, never allowed to eat the pair task.
SPREAD_TICKER_BUDGET_SECONDS = 10.0
# Consecutive fetch-budget holds after which a pair escalates to error level.
# One hold is routine (slow lane); a streak means the lane is starving this
# pair's take-profit/DCA checks and needs attention, not another quiet hold.
FETCH_BUDGET_HOLD_ESCALATION_AFTER = 5
_consecutive_fetch_budget_holds: dict = {}


def _note_fetch_budget_hold(account_id: int, bot_id: int, product_id: str) -> int:
    """Count a consecutive fetch-budget hold; error-log on a streak."""
    key = (account_id, bot_id, product_id)
    count = _consecutive_fetch_budget_holds.get(key, 0) + 1
    _consecutive_fetch_budget_holds[key] = count
    if count == FETCH_BUDGET_HOLD_ESCALATION_AFTER:
        logger.error(
            f"  Pair {product_id} held on market-data fetch budget {count}x in a"
            " row — REST lane starving this pair's take-profit/DCA checks"
        )
    return count


def _reset_fetch_budget_holds(account_id: int, bot_id: int, product_id: str) -> None:
    """Clear the hold streak after a successful market-data fetch."""
    _consecutive_fetch_budget_holds.pop((account_id, bot_id, product_id), None)


# ---------------------------------------------------------------------------
# Phase 1: Strategy Resolution
# ---------------------------------------------------------------------------


async def _resolve_strategy(
    db: AsyncSession, bot: Bot, product_id: str
) -> Tuple[Any, List[Position], Optional[Position], dict]:
    """
    Resolve the strategy instance and fetch open positions.

    Returns (strategy, all_pair_positions, existing_position, strategy_config).
    Raises ValueError if strategy type is unknown.
    """
    from app.trading_engine.position_manager import get_active_positions_for_pair

    all_pair_positions = await get_active_positions_for_pair(db, bot, product_id)
    existing_position = all_pair_positions[0] if all_pair_positions else None

    if existing_position and existing_position.strategy_config_snapshot:
        logger.info(f"    Using FROZEN strategy config from position #{existing_position.id}")
    else:
        logger.info("    Using CURRENT bot strategy config")
    strategy_config = build_effective_strategy_config(bot, existing_position)
    strategy = StrategyRegistry.get_strategy(bot.strategy_type, strategy_config)

    return strategy, all_pair_positions, existing_position, strategy_config


# ---------------------------------------------------------------------------
# Phase 2: Market Data Fetching
# ---------------------------------------------------------------------------


async def _get_spread_ticker(monitor, product_id: str) -> dict:
    """Fetch the live-spread ticker, cached briefly so pairs share one fetch."""
    async def _fetch() -> dict:
        return await monitor.exchange.get_ticker(product_id)

    return await api_cache.get_or_fetch(
        f"spread_ticker_{product_id}", _fetch, SPREAD_TICKER_CACHE_TTL_SECONDS,
    )


def _active_mark(state, product_id: str) -> bool:
    """Whether a monotonic-expiry TTL dict holds an unexpired mark for a product.

    Non-dict state (e.g. a bare mock monitor) means "no mark".
    """
    if not isinstance(state, dict):
        return False
    expiry = state.get(product_id)
    if expiry is None:
        return False
    if time.monotonic() >= expiry:
        state.pop(product_id, None)
        return False
    return True


def _note_stranded_positions(monitor, product_id: str, positions: List[Position]) -> None:
    """Warn (once per known-dead cooldown) that open positions sit on a dead product.

    Never closes or drops anything; it only makes the stranded state visible
    without a per-cycle log flood.
    """
    if not positions:
        return
    # Held pairs re-probe on a short interval so exits are never starved for
    # a whole cooldown by a wrong or stale mark. Applies independently to the
    # candle dead mark and the 404-ticker mark (either may exist alone).
    reprobe_at = time.monotonic() + KNOWN_DEAD_HELD_REPROBE_SECONDS
    ticker_until = getattr(monitor, "_ticker_unavailable_until", None)
    if _active_mark(ticker_until, product_id):
        ticker_until[product_id] = min(ticker_until[product_id], reprobe_at)
    dead_until = getattr(monitor, "_known_dead_pair_until", None)
    if not _active_mark(dead_until, product_id):
        return
    dead_until[product_id] = min(dead_until[product_id], reprobe_at)
    logged = getattr(monitor, "_stranded_logged_until", None)
    if not isinstance(logged, dict) or _active_mark(logged, product_id):
        return
    logged[product_id] = time.monotonic() + KNOWN_DEAD_PAIR_COOLDOWN_SECONDS
    logger.warning(
        "    Position(s) %s stranded on known-dead/delisted product %s"
        " (kept open; exits only if a price source exists)",
        [p.id for p in positions], product_id,
    )


async def _get_fallback_ticker_price(monitor, product_id: str) -> float:
    unavailable = getattr(monitor, "_ticker_unavailable_until", None)
    if _active_mark(unavailable, product_id):
        return 0.0
    try:
        raw_price = await monitor.exchange.get_current_price(product_id)
    except Exception as e:  # noqa: BLE001 - only "no such product" is swallowed
        from app.market_stream.repair_coordination import is_unfillable_error
        response_text = getattr(getattr(e, "response", None), "text", "")
        if isinstance(unavailable, dict) and (is_unfillable_error(e) or is_unfillable_error(response_text)):
            unavailable[product_id] = time.monotonic() + KNOWN_DEAD_PAIR_COOLDOWN_SECONDS
            logger.warning(
                "    Ticker for %s not found; not re-polling for %ds", product_id, KNOWN_DEAD_PAIR_COOLDOWN_SECONDS,
            )
            return 0.0
        raise
    try:
        current_price = float(raw_price)
    except (TypeError, ValueError):
        current_price = 0.0
    if current_price > 0 and math.isfinite(current_price):
        logger.info(f"    Current {product_id} price (from ticker): {current_price:.8f}")
        return current_price
    logger.warning(f"    No valid ticker price available for {product_id}")
    return 0.0


async def _fetch_market_data(
    monitor, bot: Bot, product_id: str,
    existing_position: Optional[Position],
    all_pair_positions: List[Position],
    strategy_config: dict,
    pair_data: Optional[dict],
) -> Tuple[float, list, dict]:
    """
    Fetch or reuse market data (candles) for the pair.

    Returns (current_price, candles, candles_by_timeframe).
    """
    if pair_data:
        logger.info("    Using pre-fetched market data")
        current_price = pair_data.get("current_price", 0)
        candles = pair_data.get("candles", [])
        candles_by_timeframe = pair_data.get("candles_by_timeframe", {"FIVE_MINUTE": candles})
        return current_price, candles, candles_by_timeframe

    # Fetch candles to get reliable price
    candles = None
    candles_by_timeframe = {}

    # For indicator-based strategies, fetch candles per-timeframe based on needed phases
    if bot.strategy_type in ("conditional_dca", "indicator_based"):
        candles, candles_by_timeframe = await _fetch_indicator_candles(
            monitor, bot, product_id, existing_position, all_pair_positions, strategy_config,
        )
    else:
        temp_candles = await monitor.get_candles_cached(product_id, "FIVE_MINUTE", 100)
        if temp_candles and len(temp_candles) > 0:
            current_price = float(temp_candles[-1].get("close", 0))
            logger.info(f"    Current {product_id} price (from candles): {current_price:.8f}")
        else:
            logger.warning(f"    No candles available for {product_id}, using fallback ticker")
            current_price = await _get_fallback_ticker_price(monitor, product_id)
        candles, candles_by_timeframe = await _fetch_legacy_candles(
            monitor, bot, product_id, candles, candles_by_timeframe, pair_data,
        )

    if bot.strategy_type in ("conditional_dca", "indicator_based"):
        current_price = 0.0
        for timeframe in sorted(candles_by_timeframe, key=lambda item: TIMEFRAME_MAP.get(item, math.inf)):
            tf_candles = candles_by_timeframe.get(timeframe)
            if not tf_candles:
                continue
            last = tf_candles[-1]
            if isinstance(last, dict):
                try:
                    current_price = float(last.get("close", 0) or 0)
                except (TypeError, ValueError):
                    current_price = 0.0
                if current_price > 0:
                    break
            elif len(last) > 4:
                try:
                    current_price = float(last[4])
                except (TypeError, ValueError, IndexError):
                    current_price = 0.0
                if current_price > 0:
                    break
        if current_price <= 0:
            logger.warning(f"    No candles available for {product_id}, using fallback ticker")
            current_price = await _get_fallback_ticker_price(monitor, product_id)

    return current_price, candles, candles_by_timeframe


async def _fetch_indicator_candles(
    monitor, bot: Bot, product_id: str,
    existing_position: Optional[Position],
    all_pair_positions: List[Position],
    strategy_config: dict,
) -> Tuple[list, dict]:
    """Fetch candles for indicator-based strategies using phase-aware timeframes."""
    phase_requirements = build_phase_candle_requirements(
        bot,
        product_id,
        all_pair_positions,
        strategy_config=strategy_config,
    )
    timeframes_needed = {
        timeframe for (required_product, timeframe), _lookback in phase_requirements.items()
        if required_product == product_id
    }
    logger.debug("  Fetching phase-applicable candles for timeframes: %s", timeframes_needed)

    # Fetch all timeframes concurrently — on a cold cache this turns N serial
    # exchange round-trips into one (the candle cache is already concurrency-safe,
    # since multiple bots hit it at once under multi_bot_monitor).
    results = await asyncio.gather(*[
        monitor.get_candles_cached(
            product_id=product_id, granularity=tf,
            lookback_candles=phase_requirements[(product_id, tf)],
        )
        for tf in timeframes_needed
    ])

    candles_by_timeframe = {}
    for timeframe, tf_candles in zip(timeframes_needed, results):
        if tf_candles:
            logger.info(f"    Got {len(tf_candles)} candles for {timeframe}")
            candles_by_timeframe[timeframe] = tf_candles
        else:
            logger.warning(f"    No candles returned for {timeframe}")

    if not candles_by_timeframe:
        logger.warning(f"    No candles available for {product_id}")
        return [], {}

    candles = list(candles_by_timeframe.values())[0]
    return candles, candles_by_timeframe


async def _fetch_legacy_candles(
    monitor, bot: Bot, product_id: str,
    candles: Optional[list], candles_by_timeframe: dict,
    pair_data: Optional[dict],
) -> Tuple[list, dict]:
    """Fetch candles for legacy (non-indicator-based) strategies."""
    timeframe = bot.strategy_config.get("timeframe", "FIVE_MINUTE")
    logger.info(f"  Using timeframe: {timeframe}")

    if not candles:
        candles = await monitor.get_candles_cached(
            product_id=product_id, granularity=timeframe, lookback_candles=100
        )

    if not candles:
        logger.warning(f"    No candles available for {product_id}")
        return [], {}

    if not candles_by_timeframe or len(candles_by_timeframe) == 0:
        candles_by_timeframe = {timeframe: candles}
    else:
        logger.info(
            f"  📊 Using pre-fetched candles_by_timeframe with"
            f" {len(candles_by_timeframe)} timeframes:"
            f" {list(candles_by_timeframe.keys())}"
        )

    return candles, candles_by_timeframe


# ---------------------------------------------------------------------------
# Phase 3: Signal Analysis
# ---------------------------------------------------------------------------


async def _analyze_signal(
    monitor, db: AsyncSession, bot: Bot, product_id: str, strategy: Any,
    candles: list, current_price: float, candles_by_timeframe: dict,
    existing_position: Optional[Position], strategy_config: dict,
    pre_analyzed_signal: Optional[dict], skip_ai_analysis: bool,
) -> Optional[dict]:
    """
    Analyze market signal using the strategy.

    Returns signal_data dict or None.
    """
    if pre_analyzed_signal:
        logger.info("  Using pre-analyzed signal from batch")
        return pre_analyzed_signal

    cache_key = (bot.account_id, bot.id, product_id)
    previous_indicators_from_cache = monitor._previous_indicators_cache.get(cache_key)

    # Fetch live spread only when this strategy/config can actually use it.
    # Bounded by the SMALL spread sub-budget (not the pair budget — the
    # spread runs after the market-data fetch, so a full second budget would
    # double worst-case pair time). The brief spread cache keeps 30 bots on
    # one fetch per window.
    spread_pct = None
    if strategy_needs_live_spread(bot.strategy_type, strategy_config):
        try:
            spread_pct = ticker_spread_pct(
                await asyncio.wait_for(
                    _get_spread_ticker(monitor, product_id),
                    timeout=SPREAD_TICKER_BUDGET_SECONDS,
                )
            )
        except Exception:
            logger.debug(f"Spread calc failed for {product_id} (enrichment skipped)", exc_info=True)

    if skip_ai_analysis:
        if bot.strategy_type in ("conditional_dca", "indicator_based"):
            logger.debug("  Technical check: Analyzing indicator-based signals")
            return await strategy.analyze_signal(
                candles, current_price, candles_by_timeframe,
                position=existing_position,
                previous_indicators_cache=previous_indicators_from_cache,
                db=db, user_id=bot.user_id, product_id=product_id,
                spread_pct=spread_pct,
            )
        else:
            logger.info("  ⏭️  Technical check: Evaluating conditions with cached AI values")
            return await strategy.analyze_signal(
                candles, current_price,
                position=existing_position,
                previous_indicators_cache=previous_indicators_from_cache,
                db=db, user_id=bot.user_id, product_id=product_id,
                use_cached_ai=True,
                spread_pct=spread_pct,
            )
    else:
        if bot.strategy_type in ("conditional_dca", "indicator_based"):
            logger.debug("  Analyzing indicator-based signals...")
            return await strategy.analyze_signal(
                candles, current_price, candles_by_timeframe,
                position=existing_position,
                previous_indicators_cache=previous_indicators_from_cache,
                db=db, user_id=bot.user_id, product_id=product_id,
                spread_pct=spread_pct,
            )
        else:
            return await strategy.analyze_signal(
                candles, current_price,
                position=existing_position,
                previous_indicators_cache=previous_indicators_from_cache,
                db=db, user_id=bot.user_id, product_id=product_id,
                spread_pct=spread_pct,
            )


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


# ---------------------------------------------------------------------------
# Phase 4: Signal Logging
# ---------------------------------------------------------------------------


async def _log_signal_decisions(
    monitor, db: AsyncSession, bot: Bot, product_id: str,
    signal_data: dict, current_price: float,
    existing_position: Optional[Position], indicators: dict,
    candles_by_timeframe: Optional[dict] = None,
):
    """Log AI decisions and indicator condition evaluations."""
    await _log_ai_decision(monitor, db, bot, product_id, signal_data, current_price, existing_position, indicators)
    await _log_indicator_evaluations(
        db, bot, product_id, signal_data, current_price, existing_position, indicators, candles_by_timeframe,
    )


async def _log_ai_decision(
    monitor, db: AsyncSession, bot: Bot, product_id: str,
    signal_data: dict, current_price: float,
    existing_position: Optional[Position], indicators: dict,
):
    """Log AI-based trading decisions to the database."""
    reasoning = signal_data.get("reasoning")
    ai_buy_explanation = indicators.get("ai_buy_explanation") if indicators else None
    ai_sell_explanation = indicators.get("ai_sell_explanation") if indicators else None

    should_log_ai = False
    log_signal_data = signal_data

    if reasoning and reasoning != "Technical-only check (no AI)":
        should_log_ai = True
    elif ai_buy_explanation or ai_sell_explanation:
        should_log_ai = True
        log_signal_data = _build_indicator_ai_log(signal_data, indicators, existing_position,
                                                  ai_buy_explanation, ai_sell_explanation)

    if should_log_ai:
        pair_info = {"current_price": current_price}
        # Reuse existing_position from the call chain instead of re-querying
        open_positions_list = [existing_position] if existing_position else []
        await monitor.log_ai_decision(db, bot, product_id, log_signal_data, pair_info, open_positions_list)
        logger.info(f"  📝 Logged AI decision for {product_id}")


def _build_indicator_ai_log(
    signal_data: dict, indicators: dict, existing_position: Optional[Position],
    ai_buy_explanation: Optional[str], ai_sell_explanation: Optional[str],
) -> dict:
    """Build enriched signal data for indicator-based AI logging."""
    base_order = signal_data.get("base_order_signal", False)
    safety_order = signal_data.get("safety_order_signal", False)
    take_profit = signal_data.get("take_profit_signal", False)

    ai_buy_score = indicators.get("ai_buy_score", 0) or 0
    ai_sell_score = indicators.get("ai_sell_score", 0) or 0

    has_position = existing_position is not None
    if take_profit and has_position:
        decision = "sell"
        confidence = ai_sell_score
        reasoning = ai_sell_explanation or "Take profit conditions met"
    elif base_order or safety_order:
        decision = "buy"
        confidence = ai_buy_score
        reasoning = ai_buy_explanation or "Buy conditions met"
    else:
        decision = "hold"
        if has_position:
            confidence = max(ai_buy_score, ai_sell_score)
            combined_parts = []
            if ai_buy_explanation:
                combined_parts.append(f"AI Buy: {ai_buy_explanation}")
            if ai_sell_explanation:
                combined_parts.append(f"AI Sell: {ai_sell_explanation}")
            reasoning = " | ".join(combined_parts) if combined_parts else "Conditions not met"
        else:
            confidence = ai_buy_score
            reasoning = ai_buy_explanation or "Waiting for buy conditions"

    return {
        **signal_data,
        "signal_type": decision,
        "reasoning": reasoning,
        "confidence": confidence,
    }


async def _log_indicator_evaluations(
    db: AsyncSession, bot: Bot, product_id: str,
    signal_data: dict, current_price: float,
    existing_position: Optional[Position], indicators: dict,
    candles_by_timeframe: Optional[dict] = None,
):
    """Log indicator condition evaluations for indicator-based bots."""
    condition_details = signal_data.get("condition_details")
    if not condition_details:
        return

    # Skip logging when no conditions are met and no position exists.
    # This is the common case (~88% of evaluations) and generates
    # write noise that overwhelms SQLite with lock contention.
    has_any_signal = (
        signal_data.get("base_order_signal")
        or signal_data.get("safety_order_signal")
        or signal_data.get("take_profit_signal")
    )
    if not has_any_signal and existing_position is None:
        return
    candle_start = None
    candle_close = None
    evaluation_latency_ms = None
    if candles_by_timeframe:
        try:
            decision = execution_decision_from_candles(
                account_id=bot.account_id,
                bot_id=bot.id,
                category_user_id=bot.user_id,
                product_id=product_id,
                candles_by_timeframe=candles_by_timeframe,
                as_of_timestamp=int(utcnow_epoch()),
                allow_trailing_open=True,
            )
            candle_start = datetime.fromtimestamp(decision.candle_start, tz=timezone.utc).replace(tzinfo=None)
            candle_close = datetime.fromtimestamp(
                decision.candle_start + TIMEFRAME_MAP[decision.timeframe], tz=timezone.utc,
            ).replace(tzinfo=None)
            evaluation_latency_ms = max(0.0, (utcnow() - candle_close).total_seconds() * 1000)
        except Exception:
            logger.debug("Could not derive REST indicator log candle timing for %s", product_id, exc_info=True)

    has_position = existing_position is not None

    # Check if position has DCA slots available
    dca_slots_available = False
    if has_position and existing_position:
        config = existing_position.strategy_config_snapshot or bot.strategy_config or {}
        effective_max = effective_max_safety_orders(config)  # configured + grace
        entry_trades = entry_trades_for_position(existing_position)  # buys for long, sells for short
        safety_orders_completed = count_deployed_safety_orders(entry_trades)  # sums cascade levels
        dca_slots_available = safety_orders_completed < effective_max

    logged_any = False
    for phase, details in condition_details.items():
        if not details:
            continue
        # Skip irrelevant phases
        if not has_position and phase in ("safety_order", "take_profit"):
            continue
        if has_position and phase == "base_order":
            continue
        if phase == "safety_order" and not dca_slots_available:
            continue

        phase_signal_key = f"{phase}_signal"
        conditions_met = signal_data.get(phase_signal_key, False)
        await log_indicator_evaluation(
            db=db, bot_id=bot.id, product_id=product_id,
            phase=phase, conditions_met=conditions_met,
            evaluation_engine="rest",
            candle_start=candle_start,
            candle_close=candle_close,
            evaluation_latency_ms=evaluation_latency_ms,
            conditions_detail=details, indicators_snapshot=indicators,
            current_price=current_price,
        )
        logged_any = True

    if logged_any:
        logger.info(f"  📊 Logged indicator evaluation for {product_id}")


# ---------------------------------------------------------------------------
# Phase 5: Trade Execution
# ---------------------------------------------------------------------------


def _rest_entry_authorization(
    monitor: Any,
    bot: Bot,
    product_id: str,
    candles_by_timeframe: dict,
) -> EntryAuthorizationSession | None:
    exchange = getattr(monitor, "exchange", None)
    if not bool(getattr(exchange, "supports_stable_order_identity", False)):
        return None
    decision = execution_decision_from_candles(
        account_id=bot.account_id,
        bot_id=bot.id,
        category_user_id=bot.user_id,
        product_id=product_id,
        candles_by_timeframe=candles_by_timeframe,
        as_of_timestamp=int(utcnow_epoch()),
        allow_trailing_open=True,
    )
    return build_rest_entry_authorization_session(
        getattr(monitor, "_final_entry_authorizer", None),
        exchange,
        decision,
    )


async def _execute_trades(
    monitor, db: AsyncSession, bot: Bot, product_id: str, strategy: Any,
    candles: list, current_price: float, candles_by_timeframe: dict,
    signal_data: dict, all_pair_positions: List[Position],
    strategy_config: dict, *, allow_new_entries: bool = True,
) -> dict:
    """Process existing positions for DCA/sell and open new deals if eligible."""
    same_pair_count = len(all_pair_positions)

    # Process each existing position for DCA/sell
    result = {"action": "none", "reason": "No signal"}
    for pos in all_pair_positions:
        pos_strategy_config = (
            pos.strategy_config_snapshot.copy()
            if pos.strategy_config_snapshot
            else bot.strategy_config.copy()
        )
        pos_strategy_config["user_id"] = bot.user_id
        # E2: Reuse strategy if position's frozen config matches current bot config
        if pos.strategy_config_snapshot == bot.strategy_config:
            pos_strategy = strategy
        else:
            pos_strategy = StrategyRegistry.get_strategy(bot.strategy_type, pos_strategy_config)

        pos_engine = StrategyTradingEngine(
            db=db, exchange=monitor.exchange, bot=bot, strategy=pos_strategy, product_id=product_id,
        )
        pos_result = await pos_engine.process_signal(
            candles, current_price, pre_analyzed_signal=signal_data,
            candles_by_timeframe=candles_by_timeframe, position_override=pos,
        )
        logger.info(f"  Position #{pos.id} result: {pos_result['action']} - {pos_result['reason']}")
        if pos_result.get("action") not in ("none", "hold"):
            result = pos_result

    # Check if a new simultaneous deal can be opened
    if (allow_new_entries
            and bot.is_active
            and same_pair_count > 0
            and base_order_phase_is_applicable(strategy_config, all_pair_positions)):
        logger.info(f"  🔄 All {same_pair_count} position(s) exhausted SOs — evaluating new simultaneous deal")
        new_engine = StrategyTradingEngine(
            db=db, exchange=monitor.exchange, bot=bot, strategy=strategy, product_id=product_id,
        )
        entry_authorization = _rest_entry_authorization(
            monitor, bot, product_id, candles_by_timeframe,
        )
        entry_kwargs = (
            {"entry_authorization": entry_authorization}
            if entry_authorization is not None
            else {}
        )
        new_result = await new_engine.process_signal(
            candles, current_price, pre_analyzed_signal=signal_data,
            candles_by_timeframe=candles_by_timeframe, position_override=None,
            **entry_kwargs,
        )
        logger.info(f"  New simultaneous deal result: {new_result['action']} - {new_result['reason']}")
        if new_result.get("action") not in ("none", "hold"):
            result = new_result
    elif same_pair_count == 0 and allow_new_entries:
        # No existing positions — normal flow
        engine = StrategyTradingEngine(
            db=db, exchange=monitor.exchange, bot=bot, strategy=strategy, product_id=product_id,
        )
        entry_authorization = _rest_entry_authorization(
            monitor, bot, product_id, candles_by_timeframe,
        )
        entry_kwargs = (
            {"entry_authorization": entry_authorization}
            if entry_authorization is not None
            else {}
        )
        result = await engine.process_signal(
            candles, current_price, pre_analyzed_signal=signal_data,
            candles_by_timeframe=candles_by_timeframe,
            **entry_kwargs,
        )
    elif same_pair_count == 0:
        result = {"action": "none", "reason": "REST new-entry ownership disabled"}

    return result


# ---------------------------------------------------------------------------
# Phase-boundary session settling (idle-in-transaction leak fix)
# ---------------------------------------------------------------------------


async def _settle_pair_session(db: AsyncSession) -> None:
    """End the current unit of work so no transaction spans a network/AI phase.

    Commits pending reads/writes (or rolls back on commit failure) so the
    session's connection drops out of idle-in-transaction before the next
    slow REST/AI wait. Each settle is one short commit — nothing is held
    across network calls, and SQLite never holds a write lock while waiting
    on the network either. Safe with expire_on_commit=False (no refresh
    storm on attached ORM objects).
    """
    try:
        if db.in_transaction() or db.in_nested_transaction() or db.dirty or db.new or db.deleted:
            await db.commit()
    except Exception:
        logger.warning("Phase-boundary settle commit failed; rolling back", exc_info=True)
        try:
            await db.rollback()
        except Exception:
            logger.warning("Phase-boundary settle rollback failed", exc_info=True)


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------


async def process_bot_pair(
    monitor, db: AsyncSession, bot: Bot, product_id: str,
    pre_analyzed_signal=None, pair_data=None, commit=True,
    skip_ai_analysis: bool = False,
    open_positions_count: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Process signals for a single bot/pair combination.

    Orchestrates five phases:
      1. Resolve strategy and fetch positions
      2. Fetch or reuse market data
      3. Analyze signal using strategy
      4. Log AI decisions and indicator evaluations
      5. Execute trades (DCA, sell, new deals)

    Args:
        monitor: MultiBotMonitor instance (provides exchange, caching, logging methods)
        db: Database session
        bot: Bot instance to process
        product_id: Trading pair to evaluate (e.g., "ETH-BTC")
        pre_analyzed_signal: Pre-analyzed signal from batch analysis (optional)
        pair_data: Pre-fetched market data from batch analysis (optional)
        commit: Whether to commit the database session after processing (default: True)
        skip_ai_analysis: If True, skip AI analysis and check only technical conditions

    Returns:
        Result dictionary with action/signal info
    """
    try:
        logger.info(f"  Evaluating pair: {product_id}")

        # Phase 1: Resolve strategy
        try:
            strategy, all_pair_positions, existing_position, strategy_config = await _resolve_strategy(
                db, bot, product_id
            )
        except ValueError as e:
            logger.error(f"Unknown strategy: {bot.strategy_type}")
            return {"error": str(e)}

        _note_stranded_positions(monitor, product_id, all_pair_positions)

        # Phase 2: Fetch market data (slow REST — settle Phase 1 reads first so
        # no transaction is held open across the network wait). Bounded by the
        # per-pair fetch budget: on timeout hold the previous state (fail-open)
        # instead of failing closed or burning the whole pair task budget.
        await _settle_pair_session(db)
        try:
            # Pairs with an open position (exits/DCA/TP/SL) fetch at the held
            # tier so they never queue behind bulk stream backfill. wait_for
            # creates its task inside this block, so the tier propagates.
            with (held_position_requests() if all_pair_positions else contextlib.nullcontext()):
                current_price, candles, candles_by_timeframe = await asyncio.wait_for(
                    _fetch_market_data(
                        monitor, bot, product_id, existing_position, all_pair_positions, strategy_config,
                        pair_data,
                    ),
                    timeout=PAIR_FETCH_BUDGET_SECONDS,
                )
        except asyncio.TimeoutError:
            logger.warning(
                f"  Pair {product_id} market-data fetch exceeded {PAIR_FETCH_BUDGET_SECONDS:.0f}s budget;"
                " holding previous state (fail-open)"
            )
            streak = _note_fetch_budget_hold(bot.account_id, bot.id, product_id)
            # Stay visible: no analysis ran, so record not-comparable rather
            # than vanishing from decision-observation metrics.
            recorder = getattr(monitor, "_rest_decision_recorder", None)
            record = getattr(recorder, "record_not_comparable", None)
            if callable(record):
                try:
                    record()
                except Exception:
                    logger.debug("decision recorder failed on budget hold", exc_info=True)
            return {
                "action": "hold",
                "reason": "market-data fetch budget exceeded; holding previous state",
                "fetch_budget_hold_streak": streak,
            }
        _reset_fetch_budget_holds(bot.account_id, bot.id, product_id)
        try:
            current_price = float(current_price)
        except (TypeError, ValueError):
            current_price = 0.0
        if current_price <= 0 or not math.isfinite(current_price):
            return {"error": "No valid market price available"}
        # Only fail on missing candles when we actually needed to fetch them
        # (pair_data may provide empty candles intentionally when using pre-analyzed signals)
        if not candles and not pair_data:
            return {"error": "No candles available"}

        # Stamp unrealized P&L on the open position so it's visible without
        # needing a live portfolio API call (paper trading included).
        if existing_position and current_price > 0:
            try:
                existing_position.unrealized_pnl = calculate_profit(
                    existing_position, current_price
                )["profit_quote"]
            except Exception:
                logger.debug(
                    f"Unrealized P&L stamp failed for position {existing_position.id}",
                    exc_info=True,
                )

        # Settle the unrealized-PnL stamp above before the slow analysis phase
        # (AI network calls, strategy DB reads) so it can't strand a write txn.
        await _settle_pair_session(db)

        # Phase 3: Analyze signal
        cache_key = (bot.account_id, bot.id, product_id)
        cached_previous = monitor._previous_indicators_cache.get(cache_key)
        position_previous = getattr(existing_position, "previous_indicators", None) if existing_position else None
        comparison_previous = (position_previous if position_previous else cached_previous) or None
        comparison_position = position_decision_context(existing_position)
        # Live spread-ticker fetches inside analysis are exit/DCA inputs too.
        with (held_position_requests() if all_pair_positions else contextlib.nullcontext()):
            signal_data = await _analyze_signal(
                monitor, db, bot, product_id, strategy,
                candles, current_price, candles_by_timeframe,
                existing_position, strategy_config,
                pre_analyzed_signal, skip_ai_analysis,
            )

        _submit_rest_decision_observation(
            monitor,
            bot,
            product_id,
            signal_data,
            current_price,
            candles_by_timeframe,
            all_pair_positions,
            strategy_config,
            comparison_previous,
            comparison_position,
            pre_analyzed_signal=pre_analyzed_signal,
        )

        # Update previous_indicators cache
        if signal_data and "indicators" in signal_data:
            monitor._previous_indicators_cache[cache_key] = signal_data["indicators"].copy()
            logger.debug(f"    Updated previous_indicators cache for {cache_key}")

        # Check synthetic candle threshold
        skip_result = _check_synthetic_candle_threshold(signal_data, strategy_config, product_id)
        if skip_result:
            return skip_result

        # previous_indicators is now dirty in the session — settle it here so
        # the write lands in a short unit-of-work commit instead of riding
        # along inside a transaction held across Phase 5 order placement.
        # Short commits keep SQLite green too: no write lock is ever held
        # while waiting on network/AI, and lock hold time stays minimal.
        await _settle_pair_session(db)

        if not signal_data:
            logger.warning("  No signal from strategy (returned None)")
            return {"action": "none", "reason": "No signal"}

        logger.info(
            f"  Signal data:"
            f" base_order={signal_data.get('base_order_signal')},"
            f" safety_order={signal_data.get('safety_order_signal')},"
            f" take_profit={signal_data.get('take_profit_signal')}"
        )
        logger.info(f"  🔔 Signal detected: {signal_data.get('signal_type')}")

        # Trend-alignment telemetry input (conditions contract Phase 1):
        # stash the configured trend timeframe's direction on the signal so
        # the funnel can evaluate alignment without its own candle fetch.
        _stash_trend_direction(signal_data, strategy_config, candles_by_timeframe)

        # Phase 4: Log signal decisions
        indicators = signal_data.get("indicators", {})
        await _log_signal_decisions(
            monitor, db, bot, product_id, signal_data, current_price, existing_position, indicators,
            candles_by_timeframe,
        )

        # Settle Phase 4 log writes before trade execution (order placement
        # network calls) so they never sit inside a txn held across orders.
        await _settle_pair_session(db)

        # Phase 5: Execute trades
        result = await _execute_trades(
            monitor, db, bot, product_id, strategy,
            candles, current_price, candles_by_timeframe,
            signal_data, all_pair_positions, strategy_config,
            allow_new_entries=rest_owns_new_entries(
                bot.account_id,
                bot.id,
                bot.user_id,
                StreamMarketDataConfig.from_settings(settings),
                strategy_type=bot.strategy_type,
                strategy_config=bot.strategy_config or {},
                account_eligible=await stream_account_eligible(db, bot.account_id),
                bot_market_type=bot.market_type or "spot",
                bot_exchange_type=bot.exchange_type,
            ),
        )

        logger.info(f"  Result: {result['action']} - {result['reason']}")

        if commit:
            await db.commit()

        return result

    except Exception as e:
        logger.error(f"Error processing bot {bot.name}: {e}", exc_info=True)
        # Recover the session so the next product in the batch can proceed.
        # Without this, a single "database is locked" error poisons the
        # session and cascades to ALL remaining products in the cycle.
        try:
            await db.rollback()
        except Exception:
            logger.warning("Session rollback failed after pair-processor error on bot %s", bot.name, exc_info=True)
        return {"error": str(e)}
