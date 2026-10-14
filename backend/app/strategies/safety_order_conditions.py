"""Safety-order phase conditions + grace-budget cap for IndicatorBasedStrategy.

Pure move out of ``indicator_based.py`` (no logic change) — the whole
safety-order (DCA) condition surface, which is also the surface
``T-so-per-order-backend`` extended:

* per-order condition sets: ``_so_needs_conditions``,
  ``_build_so_extra_tf_indicators``, ``_so_next_order_number``,
  ``_so_level_eval`` (plus the ``_calculate_traditional_indicators`` override
  that adds the timeframes only per-order sets need);
* the DCA trigger / price-drop condition the resolved sets feed
  (``_get_dca_reference_price``, ``_evaluate_dca_price_condition``);
* the grace-budget cap on per-order over-spend (``_resolve_grace_cap_pct``,
  ``_grace_original_budget``, ``_grace_spend_state``, ``_check_grace_cap``,
  ``_grace_cap_reason``).

``IndicatorBasedStrategy`` inherits this mixin FIRST so the
``super()._calculate_traditional_indicators(...)`` chain still reaches
``IndicatorCalculationMixin`` exactly as when the override lived in the class
body, and every ``self._so_*`` / ``self._grace_*`` call site is unchanged. The
public import surface (``IndicatorBasedStrategy``) is unchanged.
"""

import logging
from typing import Any, Dict, List, Optional

from app.indicators.phase_conditions import PhaseConditionEvaluator
from app.strategies.indicator_based_helpers import flatten_conditions
from app.strategies.safety_order_calculator import (
    count_deployed_safety_orders,
    entry_trades_for_position,
)
from app.utils.candle_utils import TIMEFRAME_MAP

logger = logging.getLogger(__name__)


class SafetyOrderConditionsMixin:
    """Per-safety-order condition sets, DCA trigger condition, grace budget cap."""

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
