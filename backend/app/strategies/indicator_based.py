"""
Indicator-Based Strategy (Unified Approach)

The unified strategy that replaces all pre-baked strategies. Users configure their
bot by selecting indicators and conditions for entry, DCA, and exit phases.

This strategy supports:
- Traditional indicators (RSI, MACD, BB%, etc.)
- Aggregate indicators (AI_BUY, AI_SELL, BULL_FLAG)
- Phase-based conditions (base order, safety order, take profit)
- All DCA features (safety orders, volume scaling, step scaling)
- Risk management (TP, SL, trailing)

Migration from old strategies:
- conditional_dca → indicator_based (conditions preserved)
- ai_autonomous → indicator_based with AI_BUY/AI_SELL conditions
- bull_flag → indicator_based with BULL_FLAG condition
- Other strategies → indicator_based with equivalent conditions
"""

import logging
import math
from app.utils.timeutil import utcnow
from app.services.pnl_service import fee_adjusted_tp_floor, resolve_take_profit_mode
from typing import Any, Dict, List, Optional, Tuple

from app.indicators.indicator_calculator import IndicatorCalculator
from app.indicators import (
    AISpotOpinionEvaluator,
    BullFlagIndicatorEvaluator,
    VWAPBounceIndicatorEvaluator,
    QFLIndicatorEvaluator,
    FearGreedIndicatorEvaluator,
)
from app.indicators.phase_conditions import PhaseConditionEvaluator
from app.strategies import (
    StrategyDefinition,
    StrategyParameter,
    StrategyRegistry,
    TradingStrategy,
)
from app.strategies.condition_mirror import ConditionMirror
from app.strategies.indicator_based_helpers import (
    flatten_conditions,
    needs_aggregate_indicators,
)
from app.strategies.indicator_based_indicators import IndicatorCalculationMixin
from app.strategies.indicator_order_sizing import IndicatorOrderSizingMixin
from app.strategies.indicator_params import INDICATOR_PARAMS
from app.strategies.safety_order_calculator import (
    count_deployed_safety_orders,
    effective_max_safety_orders,
    entry_trades_for_position,
    resolve_safety_order_sets,
)
from app.utils.candle_utils import TIMEFRAME_MAP

logger = logging.getLogger(__name__)


@StrategyRegistry.register
class IndicatorBasedStrategy(IndicatorCalculationMixin, IndicatorOrderSizingMixin, TradingStrategy):
    """
    Unified indicator-based strategy.

    All trading decisions are made by evaluating user-configured conditions
    against indicator values. This includes AI-powered indicators (ai_opinion, ai_confidence)
    and pattern detection (BULL_FLAG) alongside traditional indicators.
    """

    def get_definition(self) -> StrategyDefinition:
        return StrategyDefinition(
            id="indicator_based",
            name="Custom Bot (Indicator-Based)",
            description="Build your own bot by selecting indicators and conditions. "
            "Mix traditional indicators (RSI, MACD, BB%) with AI-powered opinions (ai_opinion, ai_confidence) "
            "and pattern detection (BULL_FLAG). Configure entry, DCA, and exit conditions.",
            parameters=[StrategyParameter(**p) for p in INDICATOR_PARAMS],
            supported_products=["ETH-BTC", "BTC-USD", "ETH-USD", "SOL-BTC", "SOL-USD", "*-BTC", "*-USD"],
        )

    def validate_config(self):
        """Validate configuration and set defaults."""
        definition = self.get_definition()

        # Set defaults for missing parameters
        for param in definition.parameters:
            if param.name not in self.config:
                self.config[param.name] = param.default

        # Initialize calculators and evaluators
        self.indicator_calculator = IndicatorCalculator()
        self.phase_evaluator = PhaseConditionEvaluator(self.indicator_calculator)
        self.ai_evaluator = AISpotOpinionEvaluator()
        self.bull_flag_evaluator = BullFlagIndicatorEvaluator()
        self.vwap_bounce_evaluator = VWAPBounceIndicatorEvaluator()
        self.qfl_evaluator = QFLIndicatorEvaluator()
        self.fear_greed_evaluator = FearGreedIndicatorEvaluator()

        # Get phase conditions from config
        self.base_order_conditions = self.config.get("base_order_conditions", [])
        self.base_order_logic = self.config.get("base_order_logic", "and")
        self.safety_order_conditions = self.config.get("safety_order_conditions", [])
        self.safety_order_logic = self.config.get("safety_order_logic", "and")
        self.take_profit_conditions = self.config.get("take_profit_conditions", [])
        self.take_profit_logic = self.config.get("take_profit_logic", "and")

        # Per-safety-order condition index (additive `safety_order_overrides` key).
        # Built once here; empty when the key is absent (today's behavior).
        self._so_override_index = resolve_safety_order_sets(self.config)
        self._so_extra_tf_indicators = self._build_so_extra_tf_indicators()

        # Track previous indicators for crossing detection
        self.previous_indicators = None

        # E8: Cache needs_aggregate_indicators result (config doesn't change per instance)
        self._needs_cache = needs_aggregate_indicators(
            flatten_conditions(self.base_order_conditions)
            + flatten_conditions(self._conditions_for_direction("base_order", "short")),
            self._so_needs_conditions(),
            flatten_conditions(self.take_profit_conditions)
            + flatten_conditions(self._conditions_for_direction("take_profit", "short")),
        )

    # =========================================================================
    # Per-safety-order conditions + grace-budget cap (T-so-per-order-backend)
    # =========================================================================

    def _so_needs_conditions(self):
        """Safety input for needs_aggregate_indicators: global + every resolved
        per-order set (custom sets may use aggregate indicators the global set
        does not). Identical to the global expression when no overrides exist."""
        if not self._so_override_index:
            return self.safety_order_conditions
        flattened = list(flatten_conditions(self.safety_order_conditions))
        for resolved in self._so_override_index.values():
            flattened.extend(flatten_conditions(resolved["conditions"]))
        return flattened

    def _build_so_extra_tf_indicators(self) -> Dict[str, set]:
        """{timeframe: {indicator names}} required only by per-order sets.

        Covers escalated overlay timeframes and custom-set indicators so the
        indicator snapshot includes them. Empty when no overrides exist.
        """
        extra: Dict[str, set] = {}
        if not self._so_override_index:
            return extra
        ordered_tfs = sorted(TIMEFRAME_MAP, key=len, reverse=True)
        for resolved in self._so_override_index.values():
            keys = self.phase_evaluator.get_required_indicators_from_expression(
                resolved["conditions"])
            for key in keys:
                for timeframe in ordered_tfs:
                    if key == timeframe or key.startswith(timeframe + "_"):
                        extra.setdefault(timeframe, set()).add(key[len(timeframe) + 1:])
                        break
        return extra

    def _calculate_traditional_indicators(
        self,
        candles_by_timeframe: Dict[str, List[Dict[str, Any]]],
        candles: List[Dict[str, Any]],
        min_candles_needed: int,
    ) -> Dict[str, Any]:
        """Snapshot plus per-order-only timeframe coverage (mixin + extra)."""
        current_indicators = super()._calculate_traditional_indicators(
            candles_by_timeframe, candles, min_candles_needed)
        if not getattr(self, "_so_extra_tf_indicators", None):
            return current_indicators
        for timeframe, names in self._so_extra_tf_indicators.items():
            if f"{timeframe}_missing_reason" in current_indicators:
                continue
            need = {n for n in names if f"{timeframe}_{n}" not in current_indicators}
            if not need:
                continue
            tf_candles = candles_by_timeframe.get(timeframe, candles)
            if len(tf_candles) < min_candles_needed:
                current_indicators[f"{timeframe}_missing_reason"] = (
                    f"not enough {timeframe} candles: {len(tf_candles)}/{min_candles_needed}"
                )
                continue
            for key, value in self.indicator_calculator.calculate_all_indicators(
                tf_candles, need, calculate_previous=True,
                prev_cache_key=self._prev_cache_key(timeframe),
            ).items():
                if key.startswith("prev_"):
                    current_indicators[f"prev_{timeframe}_{key[5:]}"] = value
                else:
                    current_indicators[f"{timeframe}_{key}"] = value
        return current_indicators

    def _so_next_order_number(self, position: Optional[Any]) -> int:
        """Next safety order to place (deployed levels + 1; 1 with no position)."""
        if position is None:
            return 1
        return count_deployed_safety_orders(entry_trades_for_position(position)) + 1

    def _so_level_eval(
        self,
        order: int,
        current_indicators: Dict[str, Any],
        previous_indicators: Optional[Dict[str, Any]],
        direction: str,
    ) -> Dict[str, Any]:
        """Evaluate one SO level's resolved condition set.

        Returns {"signal", "details", "source", "timeframes", "has_conditions"}.
        A level with no conditions is always met (matches today's gate, which
        only blocks when safety conditions exist and fail).
        """
        resolved = (self._so_override_index or {}).get(order)
        if resolved is None:
            expression, logic, source = (
                self.safety_order_conditions, self.safety_order_logic, "global")
        else:
            expression, logic, source = (
                resolved["conditions"], resolved["logic"], resolved["source"])
        expression = self._conditions_for_direction("safety_order", direction, expression)
        if not expression:
            return {"signal": True, "details": [], "source": source,
                    "timeframes": [], "has_conditions": False}
        evaluator = PhaseConditionEvaluator(self.indicator_calculator,
                                            position_direction=direction)
        signal, details = evaluator.evaluate_expression(
            expression, current_indicators, previous_indicators, logic,
            capture_details=True)
        return {"signal": bool(signal), "details": details, "source": source,
                "timeframes": sorted({d.get("timeframe") for d in details
                                      if d.get("timeframe")}),
                "has_conditions": True}

    def _resolve_grace_cap_pct(self, position: Optional[Any]) -> Optional[float]:
        """Grace-budget cap (% of the deal's ORIGINAL configured budget).

        Precedence: market > bot. None/absent at every tier means
        today's unbounded grace. Runtime coercion is defensive — save-time
        validation (bot_validation_service) owns rejection.
        """
        cfg = self.config
        product = (getattr(position, "product_id", "") or "")
        quote = ""
        if "-" in product:
            quote = product.split("-")[1].upper()
        elif cfg.get("quote_currency"):
            quote = str(cfg["quote_currency"]).upper()

        def _as_pct(value):
            if value is None or isinstance(value, bool):
                return None
            try:
                pct = float(value)
            except (TypeError, ValueError):
                return None
            return pct if pct > 0 else None

        by_market = cfg.get("grace_budget_pct_by_market")
        if isinstance(by_market, dict):
            keys = [k for k in (product, product.upper(), quote) if k]
            seen = set()
            for key in keys:
                if key in seen:
                    continue
                seen.add(key)
                if key in by_market:
                    pct = _as_pct(by_market[key])
                    if pct is not None:
                        return pct
        return _as_pct(cfg.get("grace_budget_pct"))

    # =========================================================================
    # analyze_signal() and its private helpers
    # =========================================================================

    def _get_dca_reference_price(self, position: Any, entry_trades: List) -> float:
        """
        Determine the reference price for DCA target calculation.

        Based on dca_target_reference config: "base_order", "last_buy", or "average_price".
        Direction-aware: a short's average entry is short_average_sell_price, not
        average_buy_price (which is unset for shorts).
        """
        dca_reference = self.config.get("dca_target_reference", "average_price")
        sorted_entries = sorted(
            entry_trades, key=lambda t: t.timestamp if t.timestamp else 0
        ) if entry_trades else []

        is_short = getattr(position, "direction", "long") == "short"
        if is_short:
            # average_buy_price is always 0 for shorts; fall back to the first short
            # entry's price (NOT average_buy_price, which would collapse SO triggers to 0).
            avg_entry = (getattr(position, "short_average_sell_price", None)
                         or (sorted_entries[0].price if sorted_entries else 0.0))
        else:
            avg_entry = position.average_buy_price

        if dca_reference == "base_order" and sorted_entries:
            first = sorted_entries[0]
            return first.price if first.price else avg_entry
        elif dca_reference == "last_buy" and sorted_entries:
            last = sorted_entries[-1]
            return last.price if last.price else avg_entry
        else:
            return avg_entry

    def _evaluate_dca_price_condition(
        self,
        position: Any,
        current_price: float,
        indicator_signal: bool,
        safety_order_details: List,
    ) -> bool:
        """
        Evaluate the mandatory price-drop condition for DCA safety orders.

        Calculates the next safety order trigger price and checks whether
        the current price has reached it. Appends a price_drop detail to
        safety_order_details.

        Returns:
            True if both indicator conditions AND price drop are met.
        """
        entry_trades = entry_trades_for_position(position)  # buys for long, sells for short
        safety_orders_count = count_deployed_safety_orders(entry_trades)  # sums cascade levels
        next_order_number = safety_orders_count + 1

        reference_price = self._get_dca_reference_price(position, entry_trades)

        # Calculate trigger price using the existing method (direction-aware)
        direction = getattr(position, "direction", "long")
        trigger_price = self.calculate_safety_order_price(
            reference_price, next_order_number, direction, position=position,
        )

        # Check if price target met (direction-specific)
        if direction == "long":
            price_drop_met = current_price <= trigger_price
        else:  # short
            price_drop_met = current_price >= trigger_price

        # Add price_drop as a condition detail
        price_drop_detail = {
            "type": "price_drop",
            "timeframe": "required",
            "operator": "less_equal",
            "threshold": trigger_price,
            "actual_value": current_price,
            "result": price_drop_met,
        }
        safety_order_details.append(price_drop_detail)

        # Both indicator conditions AND price drop must be met
        return indicator_signal and price_drop_met

    def _conditions_for_direction(self, phase: str, direction: str,
                                  expression: Any = None) -> Any:
        """Resolve explicit direction tags before optional short-side mirroring."""
        if expression is None:
            expression = getattr(self, f"{phase}_conditions")
        if direction != "short" or not self.config.get("enable_bidirectional", False):
            return expression
        # Explicit direction tags describe both sides already; preserve their intent.
        if any(c.get("direction") for c in flatten_conditions(expression)):
            return expression
        if phase == "safety_order":
            return expression
        if self.config.get("auto_mirror_conditions", True):
            return ConditionMirror.mirror_condition_group(expression)
        return self.config.get(f"short_{phase}_conditions", [])

    def _evaluate_phase_conditions(
        self,
        current_indicators: Dict[str, Any],
        current_price: float,
        position: Optional[Any],
        direction: Optional[str] = None,
        level_sink: Optional[Dict[int, Any]] = None,
    ) -> Tuple[bool, List, bool, List, bool, List]:
        """
        Evaluate conditions for each phase (base order, safety order, take profit).

        Handles both grouped and legacy flat condition formats via evaluate_expression.

        With per-order safety overrides, the safety headline reflects the NEXT
        order's resolved set, and (when level_sink is given) every remaining
        level next..ceiling is evaluated into it for the cascade gate.

        Returns:
            Tuple of (base_order_signal, base_order_details,
                      safety_order_signal, safety_order_details,
                      take_profit_signal, take_profit_details)
        """
        direction = direction or getattr(position, "direction", None) or "long"
        evaluator = PhaseConditionEvaluator(self.indicator_calculator, position_direction=direction)
        base_conditions = self._conditions_for_direction("base_order", direction)
        safety_conditions = self._conditions_for_direction("safety_order", direction)
        tp_conditions = self._conditions_for_direction("take_profit", direction)
        base_order_signal = bool(
            self.config.get("enable_bidirectional", False)
            and not self.base_order_conditions and not self.config.get("short_base_order_conditions")
        )
        base_order_details: List = []
        if base_conditions:
            base_order_signal, base_order_details = evaluator.evaluate_expression(
                base_conditions, current_indicators, self.previous_indicators, self.base_order_logic,
                capture_details=True
            )

        safety_order_signal = False
        safety_order_details: List = []
        if self._so_override_index:
            # Per-order headline: the NEXT order's resolved set only.
            next_order = self._so_next_order_number(position)
            level = self._so_level_eval(
                next_order, current_indicators, self.previous_indicators, direction)
            safety_order_details = level["details"]
            if level["has_conditions"]:
                if position is not None:
                    safety_order_signal = self._evaluate_dca_price_condition(
                        position, current_price, level["signal"], safety_order_details
                    )
                else:
                    safety_order_signal = level["signal"]
            if level_sink is not None:
                ceiling = effective_max_safety_orders(self.config)
                level_sink[next_order] = level
                for order in range(next_order + 1, ceiling + 1):
                    level_sink[order] = self._so_level_eval(
                        order, current_indicators, self.previous_indicators, direction)
        elif safety_conditions:
            # First evaluate the indicator conditions
            indicator_signal, indicator_details = evaluator.evaluate_expression(
                safety_conditions, current_indicators, self.previous_indicators, self.safety_order_logic,
                capture_details=True
            )
            safety_order_details = indicator_details

            # For DCA, also require the price-move condition (mandatory, regardless of
            # other conditions). _evaluate_dca_price_condition is direction-aware (it
            # uses the short sell-side reference for shorts); the old
            # `position.average_buy_price` guard skipped it for shorts (avg = 0), letting
            # short safety orders fire on indicator signal alone with no price gate.
            if position is not None:
                safety_order_signal = self._evaluate_dca_price_condition(
                    position, current_price, indicator_signal, safety_order_details
                )
            else:
                # No position means DCA not applicable
                safety_order_signal = indicator_signal

        take_profit_signal = False
        take_profit_details: List = []
        if tp_conditions:
            take_profit_signal, take_profit_details = evaluator.evaluate_expression(
                tp_conditions, current_indicators, self.previous_indicators, self.take_profit_logic,
                capture_details=True
            )

        # Armed TP: if a previous crossing fired but profit was below the floor, the
        # position is flagged tp_condition_armed=True (cleared again when the indicator
        # leaves the crossed side).  On subsequent cycles the
        # crossing requirement is dropped — we only need the indicator to still be
        # on the same side of the threshold.  If profit has now cleared the floor,
        # _compute_tp_exit will sell; if not, we continue holding.
        if (not take_profit_signal and position is not None
                and getattr(position, 'tp_condition_armed', False)
                and tp_conditions):
            armed_signal, armed_details = evaluator.evaluate_expression_as_state(
                tp_conditions, current_indicators, capture_details=True,
                legacy_logic=self.take_profit_logic,
            )
            if armed_signal:
                take_profit_signal = True
                take_profit_details = armed_details
            else:
                # Indicator left the crossed side: the exit criteria are no longer
                # met, so drop the arm (the UI "primed" glow reads this flag). A
                # later re-cross fires a fresh crossing signal on its own, so
                # selling behavior is unchanged.
                position.tp_condition_armed = False

        return (
            base_order_signal, base_order_details,
            safety_order_signal, safety_order_details,
            take_profit_signal, take_profit_details,
        )

    def _build_signal_response(
        self,
        current_indicators: Dict[str, Any],
        current_price: float,
        position: Optional[Any],
        base_order_signal: bool,
        base_order_details: List,
        safety_order_signal: bool,
        safety_order_details: List,
        take_profit_signal: bool,
        take_profit_details: List,
    ) -> Dict[str, Any]:
        """
        Store indicators for persistence and construct the signal response dict.

        Saves current_indicators as previous for the next iteration (crossing detection)
        and persists to position if available.
        """
        # Store current as previous for next iteration
        self.previous_indicators = current_indicators.copy()

        # Save current_indicators to position for persistence across check cycles
        # This enables crossing_above/crossing_below operators to work
        if position is not None and hasattr(position, 'previous_indicators'):
            position.previous_indicators = current_indicators.copy()
            logger.debug(f"Saved previous_indicators to position {position.id}")

        return {
            "signal_type": "indicator_based_check",
            "base_order_signal": base_order_signal,
            "safety_order_signal": safety_order_signal,
            "take_profit_signal": take_profit_signal,
            "indicators": current_indicators,
            "price": current_price,
            "condition_details": {
                "base_order": base_order_details,
                "safety_order": safety_order_details,
                "take_profit": take_profit_details,
            },
        }

    async def analyze_signal(
        self,
        candles: List[Dict[str, Any]],
        current_price: float,
        candles_by_timeframe: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        position: Optional[Any] = None,
        **kwargs,
    ) -> Optional[Dict[str, Any]]:
        """
        Analyze market data and evaluate phase conditions.

        Calculates all required indicators including aggregate indicators,
        then evaluates conditions for each phase (base order, safety order, take profit).
        """
        min_candles_needed = 30
        if len(candles) < min_candles_needed:
            logger.debug(f"Not enough candles: {len(candles)}, need {min_candles_needed}")
            return None

        if candles_by_timeframe is None:
            candles_by_timeframe = {"FIVE_MINUTE": candles}

        self._cache_product_id = kwargs.get("product_id")
        # Load previous_indicators for crossing detection
        self._load_previous_indicators(position, **kwargs)

        # Determine which aggregate indicators are needed (cached at init)
        needs = self._needs_cache

        # Calculate traditional indicators for each required timeframe
        current_indicators = self._calculate_traditional_indicators(
            candles_by_timeframe, candles, min_candles_needed
        )

        # Calculate aggregate indicators if needed
        await self._calculate_ai_indicators(
            needs, current_indicators, candles, current_price, position, **kwargs
        )

        if needs["bull_flag"]:
            self._calculate_bull_flag_indicators(
                candles_by_timeframe, candles, current_price, current_indicators
            )

        if needs["vwap_bounce_up"] or needs["vwap_bounce_down"]:
            self._calculate_vwap_bounce_indicators(
                candles_by_timeframe, candles, needs, current_indicators
            )

        if needs["qfl_crack"]:
            self._calculate_qfl_indicators(candles_by_timeframe, candles, current_indicators)

        if needs["fear_greed"]:
            await self._calculate_fear_greed_indicators(current_indicators)

        # Add current price
        current_indicators["price"] = current_price

        self._attach_daily_atr(candles_by_timeframe, current_indicators, current_price)

        # Inject live spread_pct from kwargs (fetched by the caller from the ticker)
        spread_pct = kwargs.get("spread_pct")
        if spread_pct is not None:
            current_indicators["spread_pct"] = spread_pct

        # Evaluate conditions for each phase
        so_level_sink: Optional[Dict[int, Any]] = {} if self._so_override_index else None
        (
            base_order_signal, base_order_details,
            safety_order_signal, safety_order_details,
            take_profit_signal, take_profit_details,
        ) = self._evaluate_phase_conditions(
            current_indicators, current_price, position, level_sink=so_level_sink)

        entry_signals = None
        if position is None and self.config.get("enable_bidirectional", False):
            short_result = self._evaluate_phase_conditions(current_indicators, current_price, None, direction="short")
            entry_signals = {"long": base_order_signal, "short": short_result[0]}
            base_order_signal = any(entry_signals.values())
            base_order_details = [
                {**detail, "direction": direction}
                for direction, details in (("long", base_order_details), ("short", short_result[1]))
                for detail in details
            ]

        response = self._build_signal_response(
            current_indicators, current_price, position,
            base_order_signal, base_order_details,
            safety_order_signal, safety_order_details,
            take_profit_signal, take_profit_details,
        )
        if entry_signals is not None:
            response["entry_signals"] = entry_signals
        if so_level_sink:
            response["so_level_signals"] = so_level_sink
        return response

    def _check_entry_conditions(self, signal_data: Dict[str, Any], direction: str) -> bool:
        """
        Check if entry conditions are met for a specific direction.

        Args:
            signal_data: Signal data with base_order_signal
            direction: "long" or "short"

        Returns:
            True if conditions met for this direction
        """
        if (not self.base_order_conditions and not self.config.get("short_base_order_conditions")):
            return True
        if self.config.get("enable_bidirectional", False):
            return signal_data.get("entry_signals", {}).get(direction, False)

        base_order_signal = signal_data.get("base_order_signal", False)

        # If no base order conditions configured, always allow entry
        if not self.base_order_conditions:
            return True

        return base_order_signal

    # =========================================================================
    # should_buy() and its private helpers
    # =========================================================================

    def _calculate_bidirectional_order_amount(
        self, direction: str, balance: float, **kwargs
    ) -> float:
        """
        Calculate the order amount for bidirectional trading mode.

        Computes direction-specific budget from aggregate value and config percentages,
        then delegates to calculate_base_order_size. Falls back to balance-based
        calculation when no aggregate value is available.
        """
        aggregate_value = kwargs.get("aggregate_btc_value", 0) or kwargs.get("aggregate_usd_value", 0)
        if aggregate_value > 0:
            bot_budget_pct = self.config.get("budget_percentage", 10.0)
            bot_total_budget = aggregate_value * (bot_budget_pct / 100.0)

            # Dynamic allocation (auto-shifting budget toward the better-performing
            # direction) isn't implemented yet -- fall back to the static split and
            # say so, rather than silently pretending the toggle does something.
            if self.config.get("enable_dynamic_allocation", False):
                logger.warning(
                    "enable_dynamic_allocation is on but not yet implemented -- "
                    "using static long/short_budget_percentage split"
                )
            long_budget_pct = self.config.get("long_budget_percentage", 50.0)
            short_budget_pct = self.config.get("short_budget_percentage", 50.0)

            # Allocate budget based on direction
            if direction == "long":
                per_position_budget = bot_total_budget * (long_budget_pct / 100.0)
            else:  # short
                per_position_budget = bot_total_budget * (short_budget_pct / 100.0)

            # Divide by the effective deal count. When the soft ceiling is on,
            # use the engine-computed effective ceiling (passed in as
            # effective_max_deals) so the base order is sized for the number of
            # deals that can actually open — not the raw configured maximum.
            # Splitting by the configured max instead would under-size every
            # base order (e.g. budget/20 when only 1 deal can fund). Mirrors the
            # batch path in batch_analyzer.py.
            effective_max_deals = kwargs.get("effective_max_deals")
            # soft_ceiling_enabled is preferred when the engine already resolved
            # column vs strategy_config via is_soft_ceiling_enabled; fall back to
            # strategy_config for standalone/unit calls.
            soft_on = bool(
                kwargs.get(
                    "soft_ceiling_enabled",
                    self.config.get("enable_soft_ceiling", False),
                )
            )
            if soft_on and effective_max_deals is not None and effective_max_deals > 0:
                deal_divisor = effective_max_deals
            else:
                deal_divisor = max(self.config.get("max_concurrent_deals", 1), 1)
            if deal_divisor > 1:
                per_position_budget /= deal_divisor

            return self.calculate_base_order_size(per_position_budget)
        else:
            # Fallback to balance-based calculation
            return self.calculate_base_order_size(balance)

    def _check_base_order_conditions(
        self, signal_data: Dict[str, Any], balance: float, **kwargs
    ) -> Tuple[bool, float, str]:
        """
        Check if a new position should open (no existing position).

        Handles both bidirectional and traditional long-only modes.
        Validates signals, calculates order amount, and checks balance sufficiency.
        """
        # Amount label for logs and reasons: the traded pair's quote currency,
        # never a hardcoded BTC (a USD bot's balances are USD). The engine passes
        # the pair's quote; fall back to the bot's configured quote, then BTC for
        # callers that know neither.
        quote_label = kwargs.get("quote_currency") or self.config.get("quote_currency") or "BTC"
        # Optional cause for a budget block (e.g. the pair pool was used up by
        # sibling deals in shared-pool mode) — surfaced in the blocker message so
        # the operator sees why, not just a zero balance.
        budget_note = kwargs.get("budget_note")
        budget_suffix = f" — {budget_note}" if budget_note else ""

        base_order_signal = signal_data.get("base_order_signal", False)
        enable_bidirectional = self.config.get("enable_bidirectional", False)

        if enable_bidirectional:
            # Bidirectional mode: check both long and short conditions
            long_signal = self._check_entry_conditions(signal_data, "long")
            short_signal = self._check_entry_conditions(signal_data, "short")

            # Neutral zone enforcement: prevent simultaneous long/short entries too close together
            if long_signal and short_signal:
                if self.config.get("enable_neutral_zone", True):
                    return False, 0.0, "Neutral zone - both signals active, waiting for clear direction"

            # Determine direction to enter
            if long_signal:
                direction = "long"
            elif short_signal:
                direction = "short"
            else:
                return False, 0.0, "No entry signal (bidirectional mode)"

            amount = self._calculate_bidirectional_order_amount(direction, balance, **kwargs)

            if amount <= 0:
                logger.warning("💰 BUDGET BLOCKER: Calculated amount is zero or negative")
                logger.warning(f"   Calculated amount: {amount:.8f} {quote_label}")
                return False, 0.0, f"Calculated {direction} entry amount is invalid ({amount:.8f} {quote_label})"

            if amount > balance:
                logger.warning(f"💰 BUDGET BLOCKER: Insufficient balance for {direction} entry")
                logger.warning(f"   Available balance: {balance:.8f} {quote_label}")
                logger.warning(f"   Required amount: {amount:.8f} {quote_label}")
                if budget_note:
                    logger.warning(f"   Cause: {budget_note}")
                shortfall = amount - balance
                shortfall_pct = shortfall / amount * 100
                logger.warning(
                    f"   Shortfall: {shortfall:.8f} {quote_label} ({shortfall_pct:.1f}%)"
                )
                return (
                    False, 0.0,
                    f"Insufficient balance for {direction} entry"
                    f" (need {amount:.8f} {quote_label}, have {balance:.8f} {quote_label})"
                    f"{budget_suffix}"
                )

            # Store direction in signal data for position creation
            signal_data["direction"] = direction

            return True, amount, f"{direction.upper()} entry (conditions met): {amount:.8f}"

        else:
            # Traditional long-only mode
            if not base_order_signal and self.base_order_conditions:
                return False, 0.0, "Base order conditions not met"

            amount = self.calculate_base_order_size(balance)

            if amount <= 0:
                logger.warning("💰 BUDGET BLOCKER: Calculated base order amount is zero or negative")
                logger.warning(f"   Available balance: {balance:.8f} {quote_label}")
                logger.warning(f"   Calculated amount: {amount:.8f} {quote_label}")
                return False, 0.0, f"Calculated base order amount is invalid ({amount:.8f} {quote_label})"

            if amount > balance:
                logger.warning("💰 BUDGET BLOCKER: Insufficient balance for base order")
                logger.warning(f"   Available balance: {balance:.8f} {quote_label}")
                logger.warning(f"   Required amount: {amount:.8f} {quote_label}")
                if budget_note:
                    logger.warning(f"   Cause: {budget_note}")
                shortfall = amount - balance
                shortfall_pct = shortfall / amount * 100
                logger.warning(
                    f"   Shortfall: {shortfall:.8f} {quote_label} ({shortfall_pct:.1f}%)"
                )
                return (
                    False, 0.0,
                    f"Insufficient balance for base order"
                    f" (need {amount:.8f} {quote_label}, have {balance:.8f} {quote_label})"
                    f"{budget_suffix}"
                )

            return True, amount, f"Base order (conditions met): {amount:.8f}"

    def _check_dca_conditions(
        self, signal_data: Dict[str, Any], position: Any, balance: float,
        dca_rounding_tolerance: float = 0.0, quote_increment: float = 0.0,
    ) -> Tuple[bool, float, str]:
        """
        Check DCA/safety order conditions for an existing position.

        Supports cascade execution: if price has dropped past multiple SO
        trigger levels, all eligible SOs are combined into a single order.
        """
        current_price = signal_data.get("price", 0)
        safety_order_signal = signal_data.get("safety_order_signal", False)

        # Skip safety orders for pattern-based positions (e.g., bull flag)
        if hasattr(position, "entry_stop_loss") and position.entry_stop_loss is not None:
            return False, 0.0, "Pattern position - DCA disabled (using TSL/TTP)"

        max_safety = self.config.get("max_safety_orders", 5)

        # Placement ceiling includes grace (bonus) SOs that fire after the configured
        # ones are spent. Grace is excluded from budget/sizing (see safety_order_calculator
        # / _shared.py); only the limit grows here.
        effective_max = effective_max_safety_orders(self.config)
        if effective_max == 0:
            return False, 0.0, "Safety orders disabled"

        # Count entry trades (buys for long, sells for short) = safety orders completed
        entry_trades = entry_trades_for_position(position)
        safety_orders_count = count_deployed_safety_orders(entry_trades)  # sums cascade levels
        if safety_orders_count >= effective_max:
            return False, 0.0, f"Max safety orders reached ({safety_orders_count}/{effective_max})"

        # Determine reference price for DCA target calculation
        reference_price = self._get_dca_reference_price(position, entry_trades)
        direction = getattr(position, "direction", "long")

        # Check if at least the next SO trigger is met
        first_so = safety_orders_count + 1
        first_trigger = self.calculate_safety_order_price(
            reference_price, first_so, direction, position=position,
        )

        if direction == "long":
            price_target_met = current_price <= first_trigger
        else:
            price_target_met = current_price >= first_trigger

        if not price_target_met:
            if direction == "long":
                return False, 0.0, f"Price not low enough for SO #{first_so} (need \u2264{first_trigger:.8f})"
            else:
                return False, 0.0, f"Price not high enough for SO #{first_so} (need \u2265{first_trigger:.8f})"

        # If safety order conditions exist (like AI_BUY), also check them.
        # With per-order overrides the gate is the NEXT order's resolved set.
        if self._so_override_index:
            first_resolved = self._so_override_index.get(first_so)
            first_has_conditions = bool(
                first_resolved["conditions"] if first_resolved is not None
                else self.safety_order_conditions)
            if first_has_conditions and not safety_order_signal:
                return False, 0.0, f"SO #{first_so} price target met but conditions not met"
        elif self.safety_order_conditions:
            if not safety_order_signal:
                return False, 0.0, f"SO #{first_so} price target met but conditions not met"

        # Per-level condition map for the cascade gate (from analyze_signal when
        # available; direct callers may omit it and get live evaluation).
        so_map = signal_data.get("so_level_signals") or {} if self._so_override_index else {}

        def _level(so_num: int) -> Dict[str, Any]:
            hit = so_map.get(so_num)
            if hit is not None:
                return hit
            return self._so_level_eval(
                so_num, signal_data.get("indicators", {}) or {},
                getattr(position, "previous_indicators", None) or self.previous_indicators,
                direction)

        # Cascade: check all remaining SO levels that current price has passed
        total_amount = 0.0
        orders_to_execute = 0
        remaining_balance = balance
        rounding_adjusted = False

        for so_num in range(first_so, effective_max + 1):
            trigger = self.calculate_safety_order_price(
                reference_price, so_num, direction, position=position,
            )

            if direction == "long" and current_price > trigger:
                break  # Price hasn't reached this level
            elif direction == "short" and current_price < trigger:
                break

            # ONE placement event per tick may cover levels N..M, but each
            # covered level's own set must pass (cascade stops at the first
            # level whose conditions fail — no one-fill-per-tick).
            if self._so_override_index and so_num != first_so:
                level = _level(so_num)
                if level["has_conditions"] and not level["signal"]:
                    break

            so_size = self._calculate_safety_order_amount(position, safety_orders_count + orders_to_execute, so_num)

            # Grace safety orders are intentional just-in-time OVERALLOCATION: when the
            # price has dropped to a grace level (so_num beyond the configured max), fund
            # the order even if it exceeds the deal's configured budget — the whole point
            # is to catch a deep dip / rebound. Bounded by effective_max (configured +
            # grace) and sized off the real base order; the wallet is the real backstop at
            # execution. Configured SOs (so_num <= max_safety) still respect the budget below.
            if so_num > max_safety and so_size > remaining_balance:
                overalloc = so_size - remaining_balance
                if not self._check_grace_cap(position, overalloc):
                    if orders_to_execute == 0:
                        return False, 0.0, self._grace_cap_reason(position, so_num, overalloc)
                    break  # Keep the configured levels; grace beyond the cap is skipped.
                position.max_quote_allowed = (position.max_quote_allowed or 0.0) + overalloc
                remaining_balance += overalloc
                logger.info(
                    f"  🌱 Grace overallocation: position #{getattr(position, 'id', '?')} "
                    f"{getattr(position, 'product_id', '?')} funding grace SO #{so_num} "
                    f"(+{overalloc:.8f} beyond configured budget)"
                )

            if so_size > remaining_balance:
                shortfall = so_size - remaining_balance
                if (
                    orders_to_execute == 0
                    and quote_increment > 0
                    and 0 < shortfall <= dca_rounding_tolerance
                ):
                    # Prior fills can drift from ideal quote sizing when the product
                    # only fills in coarse base increments. Use the remaining
                    # allocation, rounded DOWN to the exchange quote increment, so
                    # the final SO fits without weakening the position's hard cap.
                    adjusted_size = math.floor(remaining_balance / quote_increment) * quote_increment
                    if adjusted_size > 0:
                        total_amount += adjusted_size
                        remaining_balance -= adjusted_size
                        orders_to_execute += 1
                        rounding_adjusted = True
                        break

                # Budget only covers partial cascade — execute what fits
                if orders_to_execute == 0:
                    # Can't even afford the first SO. Log the position + budget context so a
                    # grace-budget-expansion miss (max_quote_allowed not grown to cover the
                    # grace SOs) is diagnosable vs. a genuine wallet shortfall.
                    _pid = getattr(position, "id", "?")
                    _prod = getattr(position, "product_id", "?")
                    _mqa = getattr(position, "max_quote_allowed", None)
                    _grace = int((self.config.get("grace_safety_orders", 0) or 0))
                    logger.warning(
                        f"\U0001f4b0 BUDGET BLOCKER: Position #{_pid} {_prod} can't afford safety order "
                        f"#{so_num} — need {so_size:.8f}, have {balance:.8f} "
                        f"(max_quote_allowed={_mqa}, configured_max={max_safety}, grace={_grace}, "
                        f"effective_max={effective_max}, deployed={safety_orders_count})"
                    )
                    return (
                        False, 0.0,
                        f"Insufficient balance for safety order #{so_num}"
                        f" (need {so_size:.8f}, have {balance:.8f})"
                    )
                break  # Stop cascade, execute what we've accumulated

            total_amount += so_size
            remaining_balance -= so_size
            orders_to_execute += 1

        last_so = first_so + orders_to_execute - 1
        if orders_to_execute == 1:
            reason = f"Safety order #{first_so}"
        else:
            reason = f"Safety order #{first_so}-#{last_so} (cascade: {orders_to_execute} orders)"

        if rounding_adjusted:
            reason += " (rounding-adjusted to remaining position budget)"

        # Record how many SO levels this (possibly combined) order deploys, so the
        # recorded trade carries dca_levels and the deployed-SO count stays accurate.
        signal_data["dca_levels"] = orders_to_execute

        # Extended per-fill diagnostics with per-order overrides: matched range
        # plus each covered level's set source and timeframes actually evaluated.
        if self._so_override_index:
            signal_data["so_fill_diagnostics"] = {
                "first_so": first_so,
                "last_so": last_so,
                "levels": [
                    {"order": n, "source": _level(n)["source"],
                     "timeframes": _level(n)["timeframes"]}
                    for n in range(first_so, last_so + 1)
                ],
            }

        return True, total_amount, reason

    def _grace_original_budget(self, position: Any) -> float:
        """The deal's ORIGINAL configured budget (base + CONFIGURED safety
        orders, no grace), recomputed deterministically every cycle.

        Reads the deal's frozen strategy_config_snapshot (prod freezes
        bot.strategy_config at creation; falls back to the live config when
        the snapshot is absent) and runs the same base budget math
        compute_grace_expanded_budget uses — expected-budget, else
        max-deal-cost off the actual base size — but with the configured
        safety-order count. Positions are re-fetched each cycle, so a
        snapshot-then-cache baseline re-baselines after every expansion and
        the cap never binds (and races the _shared.py JIT expansion); this
        recompute has no transient state and binds identically after a
        restart. Falls back to today's max_quote_allowed when sizing is
        degenerate (no entry trades), so grace on a 0-configured deal keeps
        working.
        """
        from app.trading_engine.position_manager import (
            calculate_expected_position_budget, calculate_max_deal_cost)
        snapshot = getattr(position, "strategy_config_snapshot", None)
        cfg = (snapshot if isinstance(snapshot, dict) and snapshot
               else self.config)
        entries = sorted(entry_trades_for_position(position),
                         key=lambda t: t.timestamp)
        base_sz = (entries[0].quote_amount if entries else 0.0) or 0.0
        baseline = calculate_expected_position_budget(cfg, 0.0)
        if baseline <= 0:
            baseline = calculate_max_deal_cost(cfg, base_sz)
        if baseline <= 0:
            baseline = position.max_quote_allowed or 0.0
        return baseline

    def _grace_spend_state(self, position: Any):
        """Grace-cap bookkeeping: None when uncapped, else
        (cap_pct, baseline_original_budget, spent_extra, cap_amount).

        The baseline is the deterministic recompute from
        _grace_original_budget — never a cached snapshot, so cumulative
        extra spend is measured against the original configured budget
        across cycles, restarts, and JIT expansions.
        """
        cap_pct = self._resolve_grace_cap_pct(position)
        if cap_pct is None:
            return None
        baseline = self._grace_original_budget(position)
        spent = max(0.0, (position.max_quote_allowed or 0.0) - baseline)
        return cap_pct, baseline, spent, baseline * (cap_pct / 100.0)

    def _check_grace_cap(self, position: Any, overalloc: float) -> bool:
        """True when this extra grace spend fits under the cap (or uncapped)."""
        state = self._grace_spend_state(position)
        if state is None:
            return True
        _, _, spent, cap = state
        return spent + overalloc <= cap

    def _grace_cap_reason(self, position: Any, so_num: int, overalloc: float) -> str:
        """BUDGET blocker reason for a grace level refused by the cap."""
        state = self._grace_spend_state(position)
        cap_pct, baseline, spent, cap = state
        total = spent + overalloc
        logger.warning(
            f"\U0001f4b0 BUDGET BLOCKER: Position #{getattr(position, 'id', '?')} "
            f"{getattr(position, 'product_id', '?')} grace SO #{so_num} refused by "
            f"cap on extra grace spend "
            f"(extra {total:.8f} > {cap:.8f} allowed on {baseline:.8f} original budget "
            f"at {cap_pct}%)"
        )
        return (
            f"BUDGET: safety order #{so_num} blocked by cap on extra grace spend "
            f"(extra {total:.8f} > {cap:.8f} allowed on {baseline:.8f} original budget)"
        )

    async def should_buy(
        self, signal_data: Dict[str, Any], position: Optional[Any], balance: float, **kwargs
    ) -> Tuple[bool, float, str]:
        """
        Determine if we should buy/sell based on signal data.

        Supports bidirectional trading: can initiate long (buy) or short (sell) positions.
        """
        if position is None:
            return self._check_base_order_conditions(signal_data, balance, **kwargs)
        else:
            return self._check_dca_conditions(
                signal_data,
                position,
                balance,
                dca_rounding_tolerance=kwargs.get("dca_rounding_tolerance", 0.0),
                quote_increment=kwargs.get("quote_increment", 0.0),
            )

    async def should_sell(
        self, signal_data: Dict[str, Any], position: Any,
        current_price: float,
        market_context: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str]:
        """Determine if we should sell based on signal data and TP/SL settings.

        Orchestrates the exit checks in priority order: speculative max-hold,
        then (after computing direction-aware profit) pattern-based TSL/TTP, then
        the standard percentage-based trailing-stop / stop-loss / take-profit.
        """
        take_profit_signal = signal_data.get("take_profit_signal", False)
        avg_price = position.average_buy_price

        spec = self._check_speculative_max_hold(position)
        if spec is not None:
            return spec

        # Calculate current profit (direction-aware). Longs profit as price rises;
        # shorts sold base for quote up front and profit by buying it back cheaper, so
        # they use the short_total_sold_* fields (the long fields are 0 for shorts —
        # using them gave a constant 0% and a divide-by-zero). Guard zero cost basis.
        direction = getattr(position, "direction", "long")
        if direction == "short":
            sold_quote = position.short_total_sold_quote or 0.0
            sold_base = position.short_total_sold_base or 0.0
            buyback_value = sold_base * current_price
            profit_amount = sold_quote - buyback_value
            profit_pct = (profit_amount / sold_quote * 100.0) if sold_quote > 0 else 0.0
        else:
            spent = position.total_quote_spent or 0.0
            current_value = position.total_base_acquired * current_price
            profit_amount = current_value - spent
            profit_pct = (profit_amount / spent * 100.0) if spent > 0 else 0.0

        # Track the most-favorable price since entry for trailing: the highest price for
        # longs, the lowest for shorts (a short's gains grow as price falls).
        if not hasattr(position, "highest_price_since_entry") or position.highest_price_since_entry is None:
            position.highest_price_since_entry = current_price
        elif direction == "short":
            if current_price < position.highest_price_since_entry:
                position.highest_price_since_entry = current_price
        elif current_price > position.highest_price_since_entry:
            position.highest_price_since_entry = current_price

        pattern = self._check_pattern_exit(position, current_price, avg_price, profit_pct)
        if pattern is not None:
            return pattern

        return self._check_percentage_exit(
            position, current_price, avg_price, profit_pct, direction, take_profit_signal
        )

    def _check_speculative_max_hold(self, position: Any) -> Optional[Tuple[bool, str]]:
        """Time-based forced exit for catalyst-hunt (speculative) setups. None = no exit."""
        # Speculative max-hold: time-based forced exit for catalyst-hunt setups
        # that haven't moved. Runs BEFORE PnL / TP / SL checks so we always
        # escape the bucket slot on schedule. Only active when the preset
        # set speculative_max_hold_hours — absent on all non-speculative bots.
        # See PRPs/high-risk-doubling-preset.md §Recommended Design §5.
        max_hold_hours = self.config.get("speculative_max_hold_hours")
        if max_hold_hours and getattr(position, "opened_at", None) is not None:
            age_seconds = (utcnow() - position.opened_at).total_seconds()
            if age_seconds >= float(max_hold_hours) * 3600.0:
                return (
                    True,
                    f"Speculative max hold ({max_hold_hours}h) reached — "
                    f"exiting to free the bucket slot"
                )
        return None

    def _check_pattern_exit(
        self, position: Any, current_price: float, avg_price: float, profit_pct: float
    ) -> Optional[Tuple[bool, str]]:
        """Pattern-based TSL/TTP exit (e.g. bull-flag positions). Returns None for
        non-pattern positions so the caller falls through to percentage TP/SL."""
        direction = getattr(position, "direction", "long")
        # =============================================================
        # PATTERN-BASED TSL/TTP (e.g., Bull Flag positions)
        # If position has pattern targets, use those instead of percentage-based
        # =============================================================
        # Pattern TSL/TTP is long/bull-flag oriented (risk measured DOWN from entry,
        # trailing the high). Its math breaks for shorts (entry_price=avg_buy=0 →
        # negative risk distance), so shorts skip it and use the standard inverted
        # trailing stop below.
        if (direction != "short" and hasattr(position, "entry_stop_loss")
                and position.entry_stop_loss is not None):
            entry_price = avg_price
            entry_sl = position.entry_stop_loss
            entry_tp = getattr(position, "entry_take_profit_target", None)

            # Calculate risk distance for trailing stop
            risk_distance = entry_price - entry_sl

            # Track highest price since entry for TSL
            highest = position.highest_price_since_entry or entry_price

            # Update trailing stop loss (moves up as price rises, never down)
            current_tsl = getattr(position, "trailing_stop_loss_price", entry_sl) or entry_sl

            # TSL moves up when price creates new highs (locks in profits)
            # Simple approach: TSL = highest - risk_distance (maintains original risk)
            if highest > entry_price:
                new_tsl = highest - risk_distance
                if new_tsl > current_tsl:
                    position.trailing_stop_loss_price = new_tsl
                    current_tsl = new_tsl

            # Check TSL hit
            if current_price <= current_tsl:
                return (
                    True,
                    f"Pattern TSL triggered: ${current_price:.4f}"
                    f" <= TSL ${current_tsl:.4f} (profit: {profit_pct:.2f}%)"
                )

            # Check TTP (Trailing Take Profit)
            if entry_tp is not None:
                # TTP activates when price reaches target
                tp_active = getattr(position, "trailing_tp_active", False)

                if current_price >= entry_tp:
                    if not tp_active:
                        position.trailing_tp_active = True
                        position.highest_price_since_tp = current_price
                        tp_active = True

                if tp_active:
                    # Track peak since TTP activation
                    highest_since_tp = getattr(position, "highest_price_since_tp", current_price) or current_price
                    if current_price > highest_since_tp:
                        position.highest_price_since_tp = current_price
                        highest_since_tp = current_price

                    # TTP triggers when price drops by the configured trailing
                    # deviation from the peak (matches the regular trailing-TP path;
                    # was hardcoded 1%, ignoring the bot's trailing_deviation).
                    ttp_deviation = self.config.get("trailing_deviation", 1.0)
                    ttp_trigger = highest_since_tp * (1.0 - ttp_deviation / 100.0)

                    if current_price <= ttp_trigger:
                        return (
                            True,
                            f"Pattern TTP triggered: ${current_price:.4f}"
                            f" (peak ${highest_since_tp:.4f},"
                            f" profit: {profit_pct:.2f}%)"
                        )

                    return (
                        False,
                        f"Pattern TTP active: holding for more"
                        f" (profit: {profit_pct:.2f}%,"
                        f" peak ${highest_since_tp:.4f})"
                    )

            # Pattern position still open
            return False, f"Pattern position: TSL ${current_tsl:.4f}, TP ${entry_tp:.4f}, profit: {profit_pct:.2f}%"
        return None

    def _check_percentage_exit(
        self, position: Any, current_price: float, avg_price: float,
        profit_pct: float, direction: str, take_profit_signal: bool
    ) -> Tuple[bool, str]:
        """Standard percentage-based trailing-stop / stop-loss / take-profit exit."""
        # =============================================================
        # PERCENTAGE-BASED TP/SL (standard positions without pattern targets)
        # =============================================================

        # Check trailing stop loss (direction-aware: longs trail below the high and
        # exit on a drop; shorts trail above the low and exit on a rise).
        if self.config.get("trailing_stop_loss", False):
            deviation = self.config.get("trailing_stop_deviation", 5.0)
            extreme = position.highest_price_since_entry or avg_price or current_price
            if direction == "short":
                tsl_price = extreme * (1.0 + deviation / 100.0)
                if current_price >= tsl_price:
                    return True, f"Trailing stop loss triggered at {current_price:.8f}"
            else:
                tsl_price = extreme * (1.0 - deviation / 100.0)
                if current_price <= tsl_price:
                    return True, f"Trailing stop loss triggered at {current_price:.8f}"

        # Check regular stop loss
        if self.config.get("stop_loss_enabled", False):
            sl_pct = self.config.get("stop_loss_percentage", -10.0)
            if profit_pct <= sl_pct:
                return True, f"Stop loss triggered at {profit_pct:.2f}%"

        # Determine take profit mode (with legacy fallback)
        tp_pct = self.config.get("take_profit_percentage")
        tp_mode = resolve_take_profit_mode(self.config)

        # --- FIXED mode: hard sell at TP% ---
        if tp_mode == "fixed":
            if tp_pct is not None and profit_pct >= fee_adjusted_tp_floor(position, tp_pct):
                return True, f"Take profit target reached (net of fees): {profit_pct:.2f}%"

        # --- TRAILING mode: activate trail when TP% hit, sell on deviation ---
        elif tp_mode == "trailing":
            if tp_pct is not None and profit_pct >= fee_adjusted_tp_floor(position, tp_pct):
                trailing_dev = self.config.get("trailing_deviation", 1.0)
                if not hasattr(position, "trailing_tp_active"):
                    position.trailing_tp_active = True
                    position.highest_price_since_tp = current_price

                # Track the favorable extreme since TP armed (peak for long, trough for
                # short) and trigger on the adverse reversal past the deviation.
                if position.highest_price_since_tp is None:
                    position.highest_price_since_tp = current_price
                elif direction == "short":
                    if current_price < position.highest_price_since_tp:
                        position.highest_price_since_tp = current_price
                elif current_price > position.highest_price_since_tp:
                    position.highest_price_since_tp = current_price

                extreme = position.highest_price_since_tp
                if direction == "short":
                    trigger = extreme * (1.0 + trailing_dev / 100.0)
                    if current_price >= trigger:
                        return True, f"Trailing TP triggered (profit: {profit_pct:.2f}%)"
                else:
                    trigger = extreme * (1.0 - trailing_dev / 100.0)
                    if current_price <= trigger:
                        return True, f"Trailing TP triggered (profit: {profit_pct:.2f}%)"
                return False, f"Trailing TP active (profit: {profit_pct:.2f}%)"

        # --- MINIMUM mode: TP% is floor, conditions trigger exit ---
        elif tp_mode == "minimum":
            tp_conditions = self._conditions_for_direction("take_profit", direction)
            if take_profit_signal and tp_conditions:
                min_profit = fee_adjusted_tp_floor(position, tp_pct if tp_pct is not None else 3.0)
                if profit_pct >= min_profit:
                    return True, f"Take profit conditions met (profit: {profit_pct:.2f}%, net of fees)"
                # Crossing fired but profit hasn't cleared the floor — arm the position
                # so future cycles can sell without requiring a new crossing.
                if position is not None:
                    position.tp_condition_armed = True
                return False, f"Conditions met but profit too low after fees ({profit_pct:.2f}% < {min_profit:.2f}%)"
            if not tp_conditions:
                logger.warning("Minimum TP mode with no conditions configured - will never sell via TP")

        target_str = f"{tp_pct}%" if tp_pct is not None else "conditions"
        return False, f"Holding (profit: {profit_pct:.2f}%, target: {target_str})"
