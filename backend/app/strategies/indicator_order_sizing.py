"""Order-sizing math for the indicator-based strategy."""

import logging
from typing import Any, Optional

from app.strategies.safety_order_calculator import (
    calculate_base_order_size as _calc_base_order_size,
    calculate_safety_order_size as _calc_safety_order_size,
    entry_trades_for_position,
)
from app.strategies.safety_order_spacing import target_price_from_plan

logger = logging.getLogger(__name__)


class IndicatorOrderSizingMixin:
    """Base/safety order sizing delegating to the shared safety-order math."""

    def calculate_base_order_size(self, balance: float) -> float:
        """Calculate base order size based on configuration.

        Delegates to safety_order_calculator module for the actual math.
        """
        return _calc_base_order_size(self.config, balance)

    def calculate_safety_order_size(self, base_order_size: float, order_number: int) -> float:
        """Calculate safety order size with volume scaling."""
        return _calc_safety_order_size(self.config, base_order_size, order_number)

    def calculate_safety_order_price(
        self, entry_price: float, order_number: int, direction: str = "long",
        position: Optional[Any] = None,
    ) -> float:
        """
        Calculate trigger price for safety order with step scaling.

        A locked ATR plan on the position wins (frozen at base-order fill).
        Otherwise falls back to static ``price_deviation``.

        Args:
            entry_price: Reference price (entry or average)
            order_number: Safety order number (1, 2, 3, ...)
            direction: "long" or "short"
            position: Open deal; when it has a locked plan, those prices are used

        Returns:
            Trigger price for the safety order

        For LONG: SO prices go DOWN (buy dips)
        For SHORT: SO prices go UP (short into pumps)
        """
        if position is not None:
            locked = target_price_from_plan(
                getattr(position, "safety_order_plan", None),
                order_number,
                entry_price,
                direction,
            )
            if locked is not None:
                return locked

        deviation = self.config.get("price_deviation", 2.0)
        step_scale = self.config.get("safety_order_step_scale", 1.0)

        # E7: Closed-form geometric series for cumulative deviation (O(1) instead of O(n))
        if order_number <= 0:
            total_deviation = 0.0
        elif step_scale == 1.0:
            # Linear: deviation * order_number
            total_deviation = deviation * order_number
        else:
            # Geometric series: deviation * (1 + s + s^2 + ... + s^(n-1))
            # = deviation * (step_scale^n - 1) / (step_scale - 1)
            total_deviation = deviation * (step_scale ** order_number - 1) / (step_scale - 1)

        # Apply direction-specific calculation
        if direction == "long":
            # Long: Buy when price drops below reference
            return entry_price * (1.0 - total_deviation / 100.0)
        else:  # short
            # Short: Sell when price rises above reference
            return entry_price * (1.0 + total_deviation / 100.0)

    def _calculate_safety_order_amount(
        self, position: Any, safety_orders_count: int, next_order_number: int
    ) -> float:
        """
        Compute the order size for the next safety order.

        Safety orders scale off the deal's ACTUAL base order (earliest entry trade), so
        sizing matches what was placed AND compute_grace_expanded_budget. Re-deriving the
        base from max_quote_allowed (auto-calculate) overshot once max_quote_allowed
        diverged from the placed base — grace SOs were sized off an inflated base and blew
        the deal budget (a grace SO ended up larger than the whole remaining allocation).
        Falls back to the prior per-mode derivation only when there's no usable entry
        trade (e.g. test mocks / a brand-new position).
        """
        base_order_size = self._recorded_base_order_size(position)
        if base_order_size <= 0:
            if self.config.get("auto_calculate_order_sizes", False):
                base_order_size = self.calculate_base_order_size(position.max_quote_allowed)
            else:
                base_order_size = self._manual_base_order_size(position, safety_orders_count)

        return self.calculate_safety_order_size(base_order_size, next_order_number)

    def _recorded_base_order_size(self, position: Any) -> float:
        """The deal's ACTUAL base order quote (earliest entry trade), or 0.0 if none.

        Safety orders scale off the base order that was really placed, so this is the
        single source for SO sizing in BOTH modes — keeping sizes consistent with what
        was placed and with compute_grace_expanded_budget. 0.0 means 'no usable entry
        trade' (e.g. a brand-new position or a test mock), letting each caller apply its
        own fallback.
        """
        entry_trades = entry_trades_for_position(position)
        if entry_trades:
            try:
                first = min(entry_trades, key=lambda t: t.timestamp)
            except TypeError:
                first = entry_trades[0]
            try:
                q = float(getattr(first, "quote_amount", None))
                if q > 0:
                    return q
            except (TypeError, ValueError):
                # Malformed/absent quote_amount on the recorded entry trade. We
                # fall back to 0.0 (caller re-derives the base size), but surface
                # it: a silent 0 here cascades into zero-sized safety orders.
                logger.debug(
                    "Position %s entry trade has unusable quote_amount=%r; "
                    "base-order size falls back to 0.0",
                    getattr(position, "id", "?"), getattr(first, "quote_amount", None),
                    exc_info=True,
                )
        return 0.0

    def _manual_base_order_size(self, position: Any, safety_orders_count: int) -> float:
        """Base-order quote size for manual (non-auto-calculate) sizing.

        Prefers the deal's actual base order (earliest entry trade). Reverse-engineering
        it as ``total_quote_spent / (1 + count)`` assumes every order equalled the base,
        which is wrong for any volume scaling or for ``safety_order_percentage != 100``.
        Falls back to that average only when no usable entry trade is available.
        """
        recorded = self._recorded_base_order_size(position)
        if recorded > 0:
            return recorded
        return position.total_quote_spent / (1 + safety_orders_count)
