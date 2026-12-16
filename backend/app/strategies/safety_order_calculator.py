"""
Safety Order Calculator — pure math for DCA order sizing.

Extracted from indicator_based.py to keep file sizes manageable.
These functions compute order sizes based on config values only (no ORM, no I/O).
"""

import logging
import math
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def numeric_config_value(config: Dict, key: str, default):
    """A numeric strategy-config value, rejecting non-numbers instead of passing
    them through.

    Returns ``default`` when ``key`` is absent, matching ``config.get(key, default)``.
    When the key is present but not a finite number (``None``/``null``, a string
    like ``"10"``, a bool) it raises ``ValueError`` — the raw value used to flow
    straight into arithmetic/ordering and blow up later as an opaque ``TypeError``
    (or, for a string base_order_btc with fixed_btc, get returned verbatim and fail
    at the first multiplication). Numeric strings are deliberately NOT coerced:
    no accepted config stores these keys as strings (UI types, prod data and the
    parity fixtures are all JSON numbers), so coercing would add behavior the Rust
    port does not have. The trading callers (``process_bot_pair``) catch the
    exception per pair, so a bad config skips its pair instead of crashing the loop.
    """
    if key not in config:
        return default
    value = config[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number, got {value!r}")
    return value


def effective_max_safety_orders(config: Dict) -> int:
    """Placement ceiling for safety orders = configured count + grace bonus.

    ``max_safety_orders`` is the budgeted count (drives sizing/soft-ceiling/budget — see
    ``get_total_multiplier`` / ``calculate_*_budget``). ``grace_safety_orders`` adds bonus
    SOs that fire only after the configured ones are spent; grace is NEVER part of any
    up-front budget/sizing calc. This helper is the single source for the *limit* used at
    the placement gate and cascade, so every limit site agrees. (Grace expands a deal's
    budget just-in-time when it actually crosses into grace — see _shared.py — exactly
    like manually bumping Max Safety Orders.)
    """
    configured = int(config.get("max_safety_orders", 0) or 0)
    grace = int(config.get("grace_safety_orders", 0) or 0)
    return configured + max(0, grace)


def get_total_multiplier(config: Dict) -> float:
    """Calculate the total multiplier for a full DCA cycle (base + all safety orders).

    Example: If base is 1.0 and SO is 0.5 of base with 2 SOs, total multiplier is 1.0 + 0.5 + 0.5 = 2.0.
    Accounting for volume scaling using the same geometric series logic as calculate_base_order_size.
    """
    max_safety_orders = config.get("max_safety_orders", 0) or 0
    if max_safety_orders <= 0:
        return 1.0

    volume_scale = config.get("safety_order_volume_scale", 1.0)
    safety_order_type = config.get("safety_order_type", "percentage_of_base")

    if safety_order_type == "percentage_of_base":
        so_percentage = config.get("safety_order_percentage", 50.0) / 100.0
        # Geometric series sum: 1 + so_pct * (v^0 + v^1 + ... + v^(n-1))
        if volume_scale == 1.0:
            return 1.0 + so_percentage * max_safety_orders
        else:
            return 1.0 + so_percentage * (volume_scale ** max_safety_orders - 1) / (volume_scale - 1)

    elif safety_order_type in ["fixed", "fixed_btc"]:
        # If auto_calculate is on, SO = Base. Otherwise it's fixed.
        # But for the purpose of a soft ceiling multiplier, we assume auto-calculate
        # style scaling (where SO is derived from base) to find the ratio.
        # Base (1.0) + SO1 (1.0) + SO2..SOn (geometric)
        total = 2.0
        n = max_safety_orders
        if n > 1:
            if volume_scale == 1.0:
                total += (n - 1)
            else:
                total += volume_scale * (volume_scale ** (n - 1) - 1) / (volume_scale - 1)
        return total

    return 1.0 + (max_safety_orders * 0.5)  # Fallback


def resolve_fixed_base_order_size(config: Dict) -> float:
    """Flat (non-auto-calc) base order size for a fixed/fixed_btc bot.

    Single source of truth for the btc-vs-fixed selection: prefer ``base_order_btc``
    when it's explicitly set below ``base_order_fixed`` (or the order type is
    ``fixed_btc``), otherwise ``base_order_fixed``.
    """
    # Both values are validated eagerly (Rust's c.num reads both before the
    # branch), so a non-numeric one raises regardless of which type wins.
    base_order_btc = numeric_config_value(config, "base_order_btc", 0.0001)
    base_order_fixed = numeric_config_value(config, "base_order_fixed", 0.001)
    if config.get("base_order_type", "percentage") == "fixed_btc" or (
        base_order_btc != 0.0001 and base_order_btc < base_order_fixed
    ):
        return base_order_btc
    return base_order_fixed


def calculate_base_order_size(config: Dict, balance: float) -> float:
    """Calculate base order size based on configuration.

    Note: The 'balance' passed in is already the per-position budget (accounting for
    split_budget_across_pairs if enabled). The strategy just applies the percentage
    to whatever budget it receives - no need to divide by max_concurrent_deals here.

    For fixed orders with safety orders enabled, this auto-calculates the base order
    size that fits within the budget after accounting for all safety orders (working
    backwards from total budget to determine optimal base order size).
    """
    order_type = config.get("base_order_type", "percentage")
    max_safety_orders = config.get("max_safety_orders", 0)
    auto_calculate = config.get("auto_calculate_order_sizes", False)

    if order_type == "percentage":
        # Auto-calculated percentage base orders divide the budget by the full-cycle
        # multiplier (base + all safety orders) so the base + every SO fits the budget.
        # Only the percentage_of_base safety type takes this path; a fixed safety type
        # falls through to the flat base_order_percentage below.
        if (
            auto_calculate
            and max_safety_orders > 0
            and config.get("safety_order_type", "percentage_of_base") == "percentage_of_base"
        ):
            total_multiplier = get_total_multiplier(config)
            if total_multiplier > 0:
                return balance / total_multiplier
            # Degenerate config (non-positive multiplier): fall through to flat % below
            # rather than divide by zero (CLAUDE.md rule 13 — never Infinity).

        percentage = config.get("base_order_percentage", 10.0)
        return balance * (percentage / 100.0)

    elif order_type in ["fixed", "fixed_btc"]:
        if auto_calculate and max_safety_orders > 0 and balance > 0:
            # Both safety types divide the budget by the full-cycle multiplier; the
            # series is defined once in get_total_multiplier.
            total_multiplier = get_total_multiplier(config)
            if total_multiplier > 0:
                return balance / total_multiplier
            # Degenerate config: floor to the whole budget rather than divide by zero.
            return balance
        else:
            return resolve_fixed_base_order_size(config)
    else:
        return config.get("base_order_fixed", 0.001)


def calculate_safety_order_size(config: Dict, base_order_size: float, order_number: int) -> float:
    """Calculate safety order size with volume scaling."""
    order_type = config.get("safety_order_type", "percentage_of_base")

    if order_type == "percentage_of_base":
        base_safety_size = base_order_size * (config.get("safety_order_percentage", 50.0) / 100.0)
    elif order_type in ["fixed", "fixed_btc"]:
        if config.get("auto_calculate_order_sizes", False):
            base_safety_size = base_order_size
        else:
            base_safety_size = numeric_config_value(config, "safety_order_btc", 0.0001)
    else:
        base_safety_size = config.get("safety_order_fixed", 0.0005)

    volume_scale = config.get("safety_order_volume_scale", 1.0)
    return base_safety_size * (volume_scale ** (order_number - 1))


def count_deployed_safety_orders(entry_trades, *, total_levels: int | None = None) -> int:
    """Count safety-order LEVELS deployed across a position's entry trades.

    A cascade fills several SO levels in a SINGLE trade (its ``dca_levels`` > 1),
    so counting trade rows (``len(entry_trades) - 1``) under-reports completed
    safety orders and lets the engine re-place an already-deployed level. This
    sums ``dca_levels`` and subtracts the one base order, which is identical to
    ``len - 1`` when every trade is a single level and correct for cascades.

    Legacy/unset ``dca_levels`` counts as one level.
    """
    if total_levels is None:
        total_levels = sum(int(getattr(t, "dca_levels", 1) or 1) for t in entry_trades)
    elif isinstance(total_levels, bool) or not isinstance(total_levels, int):
        raise ValueError("preaggregated safety-order levels must be an integer")
    return max(0, total_levels - 1)


def entry_trades_for_position(position) -> list:
    """Trades that ADD to a position, for its direction: buys for a long, sells
    for a short. Excludes the opposite side (a short's closing buys, a long's
    take-profit sells) so the safety-order count is correct in both directions —
    counting only buys leaves a short stuck at 0 safety orders.
    """
    trades = getattr(position, "trades", None) or []
    entry_side = "sell" if getattr(position, "direction", "long") == "short" else "buy"
    return [t for t in trades if t.side == entry_side]


# ── Per-safety-order condition sets (T-so-per-order-backend) ────────────────
# Pure resolution for the additive `safety_order_overrides` strategy_config key,
# which travels as a LIST (wire contract owned by the frontend lane):
#   [{"order_number": int, "mode": "escalate"|"custom",
#     "conditions": <expression>}]
# escalate = the global conditions with bumped per-condition timeframes (the
# bumps ride inside `conditions`; there is no separate timeframe map).
# custom = a full replacement expression for that order.
# The global safety_order_conditions stays the fallback; an absent/empty key
# resolves every order to the global set (today's behavior, byte-identical).

#: Sources reported per resolved level (extended per-fill diagnostics).
SO_SOURCE_GLOBAL = "global"
SO_SOURCE_ESCALATED = "escalated"
SO_SOURCE_CUSTOM = "custom"
SO_SOURCE_GRACE = "grace"  # preview-only: grace-range order without its own entry


def _iter_expression_conditions(expression: Any):
    """Yield (condition, flat_index) pairs for flat or grouped expressions."""
    if isinstance(expression, dict) and "groups" in expression:
        idx = 0
        for group in expression.get("groups", []) or []:
            if not isinstance(group, dict):
                continue
            for cond in group.get("conditions", []) or []:
                yield cond, idx
                idx += 1
    elif isinstance(expression, list):
        for idx, cond in enumerate(expression):
            yield cond, idx


def count_expression_conditions(expression: Any) -> int:
    """Number of conditions in a flat or grouped expression."""
    return sum(1 for _ in _iter_expression_conditions(expression))


def flatten_so_conditions(expression: Any) -> List[Dict[str, Any]]:
    """Flat condition dicts in expression order (preview fills)."""
    return [cond for cond, _ in _iter_expression_conditions(expression)
            if isinstance(cond, dict)]


def timeframes_of_expression(expression: Any) -> List[str]:
    """Sorted unique condition timeframes in an expression (preview/diagnostics)."""
    timeframes = set()
    for cond, _ in _iter_expression_conditions(expression):
        if isinstance(cond, dict) and cond.get("timeframe"):
            timeframes.add(cond["timeframe"])
    return sorted(timeframes)


def index_override_entries(overrides: Any, ceiling: int) -> Dict[int, Dict[str, Any]]:
    """Normalize the wire list to {order_number: entry}.

    First entry wins on duplicates (save validation rejects them; runtime
    stays deterministic). Anything but a list (including legacy shapes)
    yields {} so unknown input falls back to the global set.
    """
    by_order: Dict[int, Dict[str, Any]] = {}
    if not isinstance(overrides, list):
        return by_order
    for entry in overrides:
        if not isinstance(entry, dict):
            continue
        number = entry.get("order_number")
        if isinstance(number, bool) or not isinstance(number, int):
            continue
        if number <= 0 or number > ceiling or number in by_order:
            continue
        by_order[number] = entry
    return by_order


def resolve_safety_order_sets(config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """Resolve the per-order safety-condition set for every order 1..ceiling.

    Returns {order_number: {"source", "conditions", "logic"}}. Orders without
    their own override inherit the nearest-lower order's resolved set; orders
    below the first override resolve to the global set. Entries with unusable
    conditions keep the inherited set at runtime (save validation rejects
    them). Pure: no ORM, no I/O.
    """
    configured = int(config.get("max_safety_orders", 5) or 0)
    grace = int(config.get("grace_safety_orders", 0) or 0)
    ceiling = configured + max(0, grace)
    global_conditions = config.get("safety_order_conditions", [])
    global_logic = config.get("safety_order_logic", "and")
    if ceiling <= 0:
        return {}
    by_order = index_override_entries(
        config.get("safety_order_overrides"), ceiling)
    if not by_order:
        return {}

    resolved: Dict[int, Dict[str, Any]] = {}
    current = {"source": SO_SOURCE_GLOBAL, "conditions": global_conditions,
               "logic": global_logic}
    for order in range(1, ceiling + 1):
        entry = by_order.get(order)
        if entry is not None:
            mode = entry.get("mode")
            conditions = entry.get("conditions")
            if mode in ("custom", "escalate") and count_expression_conditions(conditions) > 0:
                source = SO_SOURCE_CUSTOM if mode == "custom" else SO_SOURCE_ESCALATED
                current = {"source": source, "conditions": conditions,
                           "logic": global_logic}
            # Unknown modes / empty conditions are save-rejected; at runtime
            # keep the inherited set.
        resolved[order] = current
    return resolved
